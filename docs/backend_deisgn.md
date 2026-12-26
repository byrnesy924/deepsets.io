# Backend design document
Live document to be edited through development. Holds the goals, architcture, Tech stack, and implementation plan

# Goals
- Serve the graph and the chat publicly at hobby cost: infrastructure under ~$5/month at low
  traffic; LLM spend capped by a daily budget.
- Learn data engineering and AWS by building it together, not by handing it off. The step-by-step
  plan, with who does what, is in [backend_build_plan.md](backend_build_plan.md).
- Everything as code: reproducible, reviewable, with a tested teardown path.


# Architecture

## Data layers (medallion)
Stage-by-stage map of commands, code and files, with a mind map: [pipeline_map.md](pipeline_map.md).

| Layer | What | Here | Where |
|---|---|---|---|
| **Bronze** (= raw) | Exactly what each source returned, never edited | Scraped HTML and per-run parsed rows (`docs/web_scraper_design.md`); today `data/raw/`. Later also the raw Discogs/Spotify responses | `s3://<private-bucket>/bronze/`, kept forever |
| **Silver** | Cleaned, typed, deduplicated facts, reusable by every product | `clean_data` output as immutable runs (`src/silver.py`), and from bronze a `sets_table` (one row per set, `src/silver_sets.py`); later a genres table built from the API responses in bronze | `s3://<private-bucket>/silver/` |
| **Gold** | A product for one consumer: opinionated, rebuildable from silver | The web graph: edges, communities, layout → `graph/v1/<graphVersion>.json`, with its edge plays and artist sets (`.sets.json`), plus its layout state | public bucket `graph/`, private `web-state/` |

- Nothing is enriched in bronze, so a cleaning bug can always be fixed by re-running from it.
- Communities and layout are modelling choices, so they live in gold. One silver run can give
  several graphs (`--fresh-communities`, `--relayout`).
- The silver `runId` is recorded in the graph manifest, never in the graph payload: otherwise
  re-cleaning identical data would change `graphVersion` and republish an identical graph.
- Keep small objects (HTML pages) in S3 Standard: Infrequent Access bills each object as at
  least 128 KB.
- **The chat mirrors the rendered graph by construction:** it loads the same immutable file,
  by the same `graphVersion`, through one Python reader (`src/graph_contract.py`: parse plus
  invariant checks) that the publish step also uses as its gate. Any extra data the chat needs
  (genres, dates, track names) is built in the same export run under the same `graphVersion`,
  never read from silver directly, so its artist ids always match the map's.

## Graph versioning, storage and publishing (proposed, 2026-11-23)
The web graph is **precomputed offline**, never built when someone opens the site. A visitor's
browser downloads a finished, cached JSON file from the CDN; no compute runs per visit. The only
per-request compute is the chat Lambda (contract part 6).

### Today (local)
1. `uv run python -m src.main`: raw set lists → `clean_data` → cleaned parquet in `data/processed/`
   (plus genres and the Graphistry view). Not versioned; each run overwrites.
2. `uv run python -m src.export_web_graph`: reads the cleaned parquet and the previous
   `layout_state.json` → writes `data/processed/web/graph.v1.json` and a new layout state.
   A separate command, run by hand.
3. `cd web; npm run data:sync`: copies the graph into the dev server's `web/public/data/`.

Nothing here is in git (`data/` and `web/public/data/` are not committed), and the layout state,
which can't be rebuilt, exists only on one machine.

### Target pipeline
Three jobs, each reading one versioned input and writing one versioned output:

```
scrapers ──► raw (bronze) ──► clean job (silver parquet, runId) ──► graph export job ──► publish
            set lists         src/main.py / clean_data              src/export_web_graph   S3 + CDN
```

| Step | Reads | Writes | Version id |
|---|---|---|---|
| Clean (`src/main.py` today) | raw set lists | `silver/cleaned_boiler_room_data/run=<runId>/data.parquet` + `_manifest.json` | `runId` = UTC timestamp of the run, e.g. `20261123T100000Z` |
| Graph export | one silver `runId` + the layout state that `latest.json` points at | graph JSON, new layout state, graph manifest | `graphVersion` (below) |
| Publish | the export's outputs | public graph file, then `latest.json` | same `graphVersion` |

- **Trigger (to start):** run by hand or as a manual GitHub Actions workflow after the clean
  job has uploaded a silver run (`--fresh-communities` every few months, `--relayout` for a
  redesign). Refreshes are rare, so no event wiring is needed yet.
- **Trigger (later, plan phase 6):** an S3 event on a new silver run starts the export.
- **Compute:** about 5 s today; minutes at 10× size. A laptop or a GitHub Actions runner is
  enough. Later, a Lambda container image (python-igraph, ≤ 15 min, up to 10 GB memory) fits;
  Fargate if it outgrows that.
- **Unchanged data is not republished:** if the new graph's content hash matches the current one,
  the export stops before publishing.
- One silver run can produce several graphs (e.g. a later `--fresh-communities` run on the same
  parquet), so the graph version is separate from the parquet version. The graph manifest
  records which silver `runId` it came from.

### The graph version
`graphVersion = <UTC time, compact ISO>-<sha8>`, e.g. `20261123T100000Z-3fa91c2e` (in force
since 2026-11-29; `content_hash` and `graph_version` in `src/export_web_graph.py`).
- Time part: the export's `generatedAt` in compact ISO (`YYYYMMDDTHHMMSSZ`, like the silver
  `runId`). No colons, so the id is safe as a file and folder name on every OS; sorts by time.
- `sha8`: first 8 hex characters of the SHA-256 of the canonical payload (sorted keys, no
  whitespace, UTF-8) with `generatedAt` and `graphVersion` left out. The same data gives the same hash.
- Not to be confused with the `sha256` in `latest.json` and the manifest: that one hashes the
  exact file bytes (did the upload arrive intact?); `sha8` hashes the data (is this new data?).
- Written by the exporter into the payload (contract part 2) and used unchanged as the file
  name, in `latest.json`, as the layout-state folder, in chat (`context.graphVersion`,
  `meta.graphVersion`) and in the UI. One id on both sides.
- Separate from `schemaVersion` (the shape of the file; part 4).

### Storage
Hosting moved from AWS CloudFront to **Cloudflare** on 2026-12-02 (AWS would not verify the
account for CloudFront); the data stays on AWS.
```
Worker static assets (Cloudflare)    index.html, assets/…   the built web app (`npm run deploy`)
r2://boiler-room-graph/graph/v1/<graphVersion>.json         immutable; Cache-Control: public, max-age=31536000, immutable
r2://boiler-room-graph/graph/v1/latest.json                 {graphVersion, url, sha256}; Cache-Control: public, max-age=60
s3://<private-bucket>/silver/cleaned_boiler_room_data/run=<runId>/data.parquet
s3://<private-bucket>/silver/cleaned_boiler_room_data/run=<runId>/_manifest.json
s3://<private-bucket>/web-state/<graphVersion>/layout_state.json
s3://<private-bucket>/web-state/<graphVersion>/manifest.json
```
- **Site:** uploaded with each Worker version (`wrangler deploy`), separate from the graph, so a
  site deploy can never change or delete graph files. Previous deploys' hashed assets stay
  reachable, so open tabs keep working.
- **Graph bucket (Cloudflare R2):** no public URL; only the Worker reads it (binding) and serves
  it at `map.deepsets.io/graph/*`, cached at the edge by path. The site, the graph and `/api/*`
  share one origin, so no CORS headers are needed. R2 speaks the S3 API, so the publisher uses
  the same `S3Storage` code with an R2 endpoint.
- **Private bucket (AWS S3):** never served. Versioning on. The layout state is the one file that
  can't be rebuilt: losing it moves every island on the next export.
- **Graph manifest** (`manifest.json`): `graphVersion`, `schemaVersion`, `sha256`, silver
  `runId`, exporter git commit, flags used (`--fresh-communities`, `--relayout`), node and edge
  counts, and the exporter's stability line (islands kept, core artists unmoved).
- **Silver manifest** (`_manifest.json`): `runId`, raw inputs read, row count, git commit.

### Publishing a new graph
1. Export: read the silver run and the layout state of the current `latest.json` version.
2. Validate the payload against `schemaVersion` (contract tests); stop on failure.
3. Upload `graph/v1/<graphVersion>.json`; read it back and check the SHA-256.
4. Upload the layout state and manifest under `web-state/<graphVersion>/`.
5. Overwrite `latest.json` with the new version. No invalidation: its 60 s `Cache-Control` is
   the only staleness (the site follows within about 2 minutes).

Steps 3–4 come before 5, so `latest.json` never points at a missing file.

- **Rollback:** overwrite `latest.json` with an earlier version (its file is still there).
  The next export warm-starts from that version's layout state.
- **Retention:** keep the last 10 graph versions; never delete the version `latest.json` points
  at or the one before it (open tabs and chat answers may still name it). Each version is its
  own key, and bucket lifecycle rules work by age, not by "keep the newest N keys", so the publish
  script deletes the old versions. Keep every layout state and manifest (small).

### What a visit does
1. The browser loads the site from Cloudflare's static-asset store (the Worker code doesn't run).
2. It fetches `graph/v1/latest.json` (tiny, cached ≤ 60 s), then the versioned graph file it
   names (cached forever at the edge and in the browser). These two run the Worker, which reads R2
   only on an edge-cache miss.
3. All layout, colours and communities are already in the file; the browser only draws.
4. Chat questions go to `/api/v1/*`; the Worker passes them through to the chat Lambda, which
   fetches the graph named in `latest.json` from the same public URLs and keeps it in memory
   between requests until the pointer changes.

### Local development
Export, `npm run data:sync`, dev server (`npm run dev -- --mode published` follows a locally
published `latest.json`; `npm run worker:dev` runs the real Worker). Production builds use
`--mode published`. Runbook: `docs/pipeline_map.md`, section A.

## Cloud architecture (Cloudflare edge + AWS, 2026-12-04)
```
                    ┌──────── Cloudflare: one Worker at map.deepsets.io (free plan) ────────┐
 browser ─────────► │ /*            → static assets (web app; Worker code doesn't run)       │
                    │ /graph/v1/*   → Worker → R2 bucket boiler-room-graph (edge-cached)     │
                    │ /api/v1/*     → Worker → AWS Lambda Function URL (chat; streamed,      │
                    │                 not cached; secret header + client IP added; phase 4)  │
                    └────────────────────────────────────────────────────────────────────────┘
 chat Lambda ─────► graph over HTTPS (map.deepsets.io/graph/v1/) · SSM (LLM key, origin secret)
                    · DynamoDB (rate limits, spend, feedback) · LLM API
 laptop / GitHub Actions (AWS: OIDC role, no stored key; Cloudflare: scoped tokens)
   clean ─► silver run ─► S3 private bucket ─► export ─► publish ─► R2 (graph) + S3 web-state/
```
Infrastructure as code: `infra/bootstrap`, `infra/account` (budgets, GitHub OIDC provider),
`infra/pipeline` (private bucket, publisher role), `infra/edge` (Cloudflare zone `deepsets.io`,
R2 bucket); the Worker is deployed by wrangler from `web/wrangler.jsonc`; `infra/chat` in phase 4.

## Cost principles
Cost is a first-class requirement. Rules for every design choice:
1. **No always-on resources.** Everything is pay-per-use and scales to ~$0 when idle.
2. **Precompute static files rather than serve APIs.** Cloudflare serves them on its free plan
   (static assets free and unlimited; R2 has no egress fees). Only chat runs compute per request.
3. **No database until a query needs one.** The graph (0.45 MB gzip) fits in a Lambda's memory;
   silver data is parquet in S3. Add Postgres only when a concrete query can't be answered from
   files.
4. **Guardrails before resources:** a budget alarm exists before the first billable resource;
   chat has per-client and global daily caps, plus a spend limit at the LLM provider.
5. **Every resource is in IaC, tagged `project=boiler-room-analytics`, and can be destroyed.**

| Not used (for now) | Idle cost | Why not | Revisit when |
|---|---|---|---|
| NAT gateway, VPC Lambdas | ~$32+/month per NAT | Nothing needs a private network | A private database exists |
| RDS / Aurora Postgres | ~$12–45+/month | Files are enough at this size | Ad-hoc SQL over many runs is needed |
| API Gateway | per request | HTTP APIs don't stream; Function URLs are free | Need usage plans or API keys |
| AWS WAF | $5+/month | DynamoDB rate limits, plus Cloudflare's free rate-limiting rule | Abuse that the caps don't stop |
| AWS CloudFront, Route 53 | ~$0–1/month | AWS refused to verify the account for CloudFront (2026-12-02); Cloudflare's free plan covers CDN and DNS | The account is verified and AWS-only hosting is wanted (draft in git history: `infra/web`) |
| Secrets Manager | $0.40/secret/month | SSM SecureString (standard tier) is free | Need automatic rotation |
| Step Functions, ECR | small | One manual job doesn't need orchestration | Phase 6 automation |
| Neptune, OpenSearch / vector DB | $$ | In-memory graph tools answer the chat's questions | Graph grows far beyond memory |

# Tech Stack
| Concern | Choice | Notes |
|---|---|---|
| Infrastructure as code | Terraform (decided 2026-11-26) | S3 backend with native lockfile (no DynamoDB lock table) |
| Identity | IAM Identity Center (SSO) for people; GitHub OIDC role for CI; scoped Cloudflare tokens (GitHub environment secrets) | No long-lived AWS keys; Cloudflare doesn't accept GitHub OIDC, so its CI tokens are narrow, expiring and rotated |
| Storage | AWS S3 private bucket (silver, web-state; versioned, Block Public Access); Cloudflare R2 graph bucket (no public URL) | R2 through the S3 API (`S3Storage` + `r2_client`) |
| Edge / CDN | Cloudflare Worker with static assets, at `map.deepsets.io` (free plan) | One origin for site, graph and API; security headers from `web/security/headers.json` |
| DNS | Cloudflare (zone `deepsets.io`; registrar Porkbun) | Free; replaces Route 53 |
| Batch jobs | Python via `uv`, run locally or in GitHub Actions | Lambda container later (phase 6) |
| Chat compute | Lambda with a Function URL and response streaming | Python (decided 2026-11-26) |
| Chat state | DynamoDB on-demand, TTL | Rate limits, daily spend, feedback |
| Secrets | SSM Parameter Store SecureString | Value set by hand, never in Terraform state |
| Monitoring | CloudWatch logs (14-day retention), alarms, SNS email; AWS Budgets | |
| Local AWS testing | `moto` | No real AWS in unit tests |


# Implementation plan / approach
- Make sure back end matches the contract created by the front end in [front_end_design.md](front_end_design.md); see the contract below.
- Built together, phase by phase, in the order that keeps cost lowest. The detailed plan, with
  roles, concepts, checks and costs per step: [backend_build_plan.md](backend_build_plan.md).

| Phase | What | Monthly cost |
|---|---|---|
| 0 | Account, guardrails, IaC bootstrap | $0 |
| 1 | Local pipeline changes (graphVersion, silver runs, publish script), no AWS | $0 |
| 2 | Storage (S3 private bucket, R2) and hosting (Cloudflare Worker, DNS) | ~$0 |
| 3 | Publishing from GitHub Actions (OIDC), rollback, retention | ~$0 |
| 4 | Chat backend (Lambda streaming, DynamoDB limits, SSM key) | ~$0–2 + LLM tokens (capped) |
| 5 | Observability and cost review | ~$0 |
| 6 | Later: precomputed time-filter and tiered files, automated triggers | small |

# TODO
1. **Periodic fresh community detection.**
   - The web export warm-starts communities (Leiden from last run's membership) so the map stays stable across data refreshes. Warm-started communities drift slowly from what a fresh detection would find.
   - Every few months, schedule a fresh run: `uv run python -m src.export_web_graph --fresh-communities`. The layout still warm-starts, so the map moves little. Run it early if the warm partition's modularity falls clearly below a fresh run's.
   - Keep `--relayout` (fresh communities and fresh layout) for deliberate map redesigns only.
   - Persist `layout_state.json` between runs: the warm start depends on it.
   - See README TODO 11 and front_end_design.md, 3.3.
2. **Cloud guardrails (plan phase 0):** secure the account (root MFA, SSO user), budget alerts,
   choose Terraform or CDK, bootstrap the IaC state bucket, practise a plan/apply/destroy.
3. **Graph versioning and publishing, local part (plan phase 1):**
   - add `graphVersion` to the exporter (contract change: `src/export_web_graph.py`, `web/src/datasource/contract.ts`, both docs);
   - shared sample payload for the cross-language contract test;
   - version the clean job's parquet by `runId` with a manifest;
   - `publish` script (validate, upload, hash check, pointer, skip if unchanged, rollback, retention), tested with `moto`;
   - `StaticFileSource` follows `latest.json`.
4. **Storage and hosting (plan phase 2):** done 2026-12-04. Private versioned S3 bucket
   (`layout_state.json` backed up on day one), R2 graph bucket, Cloudflare Worker at
   `map.deepsets.io`, cache headers checked with `curl`.
5. **Publishing automation (plan phase 3):** done 2026-12-04. GitHub OIDC role with least
   privilege, a manual publish workflow and a site deploy workflow, a rehearsed rollback.
6. **Chat endpoint and feedback endpoint (plan phase 4)** to contract part 6 (requirements in
   6.6). The front end's mock streams from stage 6 are the reference examples. Python Lambda with
   response streaming (decided 2026-11-26) behind the Worker's `/api/*` proxy, with a **dummy chat
   core** (a thinking step, then "I don't know!") so the back end is complete without any LLM.
7. **Observability and cost (plan phase 5):** log retention, alarms with email, cost allocation
   tag, monthly cost review.
8. **Time filter (plan phase 6; README TODO 10, contract part 5):** precompute static files
   first; add a live `GET /graph?from&to` endpoint only if arbitrary ranges are needed.
9. **Automated export trigger (plan phase 6):** S3 event on a new silver run → Lambda container,
   once refreshes are frequent.
10. **Remove duplicate sets in silver** on (DJ, date, platform). Found 2026-11-29: the Loods set
    of 2018-09-15 appears twice (11 duplicate `(DJ, Date, Number)` rows), inflating its edge
    weights. `platform` (the source site) doesn't exist yet; it arrives with multiple scrapers
    (`docs/web_scraper_design.md`, stage 6, cross-site deduplication). Until then the silver
    `duplicate_tracks` check warns and lists the affected sets.
11. **Chat AI engineering (separate feature, after plan phase 4):** replace the dummy chat core
    with the real one behind the same Python interface: the LLM loop, the four graph tools
    (`search_nodes`, `get_neighbours`, `shortest_path`, `community_summary`), prompts, grounding
    (6.6 #3, #11), and evaluation. Choose the provider here: Anthropic API (key in SSM) or Amazon
    Bedrock (IAM permission; check model access and quotas first); compare on the real prompts'
    token counts, with prompt caching; the model choice dominates cost. The only back-end change
    is that credential (SSM parameter or Bedrock permission on the chat role) plus the provider's
    monthly limit; the phase 4 caps (daily spend, concurrency) apply from the first real call.
    - **Cancellation (contract 6.6 #7):** Lambda keeps a streaming function running after the
      client leaves, so add an explicit cancel: `POST /api/v1/chat/cancel {messageId}` writes
      `cancel#<messageId>` (TTL) to `deepsets-chat`; the front end's Stop button calls it, and
      the Worker calls it when the visitor's connection drops mid-stream (it learns `messageId`
      from `meta`); the harness checks the flag every 1-2 s while the core runs and closes the
      core (its ``finally`` stops the model call). A contract change: both design docs,
      `contract.ts` / the chat transport, `src/chat/`.

# Front end ↔ back end contract
**Kept identical in `docs/front_end_design.md` and `docs/backend_deisgn.md`; change both
together.** Status: parts 1–4 are in force today; the local exporter plays the back end.
Part 5 (the API) is proposed for stages 5–7. Part 6 (chat) is agreed (2026-11-23); the front
end is built against recorded mock streams (`web/src/chat/mockStreams.ts`); the back end is not
yet built.

### 1. Who owns what
| Back end (Python, offline jobs) | Front end (`web/`, browser) |
|---|---|
| Scraping, cleaning, artist merging | Rendering (Sigma.js), interaction, search |
| Edges and their types/weights (`src/network_analytics.py`) | Level of detail: which edges and labels show at which zoom |
| Communities (`src/web_communities.py`) and layout (`src/web_layout.py`) | Colours, theme, island labels and links drawn from the payload |
| The layout state (`layout_state.json`): private, never served | Validating every payload before use (`web/src/datasource/contract.ts`) |
| Publishing the graph artifact | Reading it only through `GraphSource` (`web/src/datasource/source.ts`) |

The front end never computes edges, communities or positions. If a feature needs one of them
(e.g. the time filter), the back end provides it.

### 2. The graph artifact
- **Payload:** graph contract v1 (`docs/front_end_design.md`, section 1.1). The reference
  implementation is `src/export_web_graph.py`; the front end's validator is the valibot schema in
  `web/src/datasource/contract.ts`.
- **Delivery now:** one JSON file, fetched from `VITE_GRAPH_URL` (default `/data/graph.v1.json`).
- **Delivery with the back end (in force since 2026-12-02):** precomputed offline and served from
  Cloudflare R2 by the site's Worker at `/graph/v1/`, same origin as the site; nothing is
  computed when a visitor loads the site. Pipeline, storage layout and
  publish steps: `docs/backend_deisgn.md`, "Graph versioning, storage and publishing".
  - Each artifact is immutable at a versioned path, `graph/v1/<graphVersion>.json`, and is cached forever.
  - A small pointer, `graph/v1/latest.json` = `{ "graphVersion", "url", "sha256" }`, has a short cache. The front end reads the pointer first.
- **`graphVersion` (in force 2026-11-29, additive to v1):** `<UTC time, compact ISO>-<sha8>`,
  e.g. `20261123T100000Z-3fa91c2e` (no colons: it is also a file and folder name). `sha8` is
  the first 8 hex characters of the SHA-256 of the canonical payload without `generatedAt` and
  `graphVersion`. The exporter writes it into the payload; the same string names the file, the
  pointer, the layout state and the chat's `graphVersion`, so front end and back end share one
  id. Identical data gives the same hash and is not republished.
  - Tolerant reader: the front end accepts files without it (exported earlier) and uses
    `generatedAt` instead. Required from schema v2.
- **HTTP:** GET only; `Content-Type: application/json`, UTF-8; gzip or brotli; CORS allows the
  front end's origin only.

### 3. What the back end guarantees for every artifact
- It validates against its `schemaVersion` before publishing; the same contract tests run on both sides.
- Node `id`s are unique and non-empty, and every edge end is a node.
  - Today an `id` is the artist name. Stable artist IDs come with README TODO 6, which is a contract change.
- **Deterministic and stable:**
  - The same input gives the same artifact, apart from `generatedAt` (`SEED=42`).
  - Communities and layout warm-start from the previous run, so a refresh moves the map as little as the data allows.
- **`community` is a rank by size within one export, not a stable ID.** A stable island key
  (`communityKey`, already kept in the layout state) is planned for v2, so colours, labels and
  bookmarks survive refreshes.
- **Size:** the full graph stays under ~5 MB gzip (0.45 MB today). Beyond that, tiered loading (part 5).

### 4. Versioning and the refresh cycle
- **Two versions:** `schemaVersion` is the shape of the file; `graphVersion` (part 2) is one
  build of the data. A shared sample payload (`docs/contract/graph.v1.sample.json`, in force
  2026-11-29) is a golden file: the exporter's tests check their output equals it, and the
  front end's tests check it validates. So the two `schemaVersion` constants and edge types
  can't drift. Regenerate it deliberately (`UPDATE_CONTRACT_SAMPLE=1`) and review the diff.
- **`schemaVersion`:** any change to shape or meaning bumps it. The front end rejects versions it
  doesn't know, with a clear error. During a change, the back end publishes the old and new
  versions side by side until the front end has switched.
- **Every data refresh:**
  - rebuild edges;
  - re-detect communities with Leiden, warm-started from the previous membership;
  - warm-start the layout;
  - publish the artifact and save the layout state.
  - Record the exporter's stability line (islands kept, core artists unmoved) with the run.
- **Every few months: fresh communities** (`--fresh-communities`).
  - Why: warm starts drift slowly from what a fresh detection would find.
  - The layout still warm-starts, so islands that survive keep their place.
  - Also do it early if the warm partition's modularity falls clearly below a fresh run's.
- **A full relayout** (`--relayout`) happens only for a deliberate map redesign: everyone's
  mental map resets.

### 5. API (proposed, stages 5–7)
- Same node and edge records as v1, under `/api/v1/`.
- Responses for one artifact version are immutable, with an `ETag`.
- Errors return the HTTP status plus `{ "error": { "code", "message" } }`. The front end maps them to its `GraphLoadError` kinds (`network`, `http`, `parse`, `schema`, `version`).

| Endpoint | Returns | Front-end use |
|---|---|---|
| `GET /graph/overview` | top artists per community + island-to-island links | first paint at 10× size |
| `GET /communities/{key}` | one island's nodes and internal edges | zooming into an island |
| `GET /nodes/{id}/neighbourhood?depth=1` | ego graph | selection, chat focus |
| `GET /graph?from=YYYY-MM-DD&to=YYYY-MM-DD` | edges re-weighted over the date range; positions from the base map | time filter (README TODO 10) |
| `GET /edges/plays?type=&source=&target=` | plays (date, DJ, artist, track) behind one edge, paged | edge click, stage 9 |
| `POST /edges/plays:batch` | plays for up to 50 edges | path songs, stage 9 |
| `POST /chat` | streamed answer (SSE), see part 6 | GraphRAG chat |
| `POST /chat/feedback` | `204`, see part 6.5 | thumbs up / down |

**Edge plays (stage 9; implemented 2026-12-08):** the plays behind one edge, so the front end can show why two
artists are linked.
- `GET` takes `graphVersion` (of the loaded map), `type`, `source`, `target` (the edge's identity
  in the graph), optional `limit` (default 50, max 100) and `cursor`. `POST …:batch` takes
  `{ graphVersion, edges: [{type, source, target}], limit }` (≤ 50 edges, per-edge `limit`
  default 20) and returns `{ results: [...] }`, one per edge in
  request order.
- Response per edge: `{ graphVersion, edge: {type, source, target}, total, plays: [...], nextCursor? }`.
  `total` equals the edge's `weight` in that graph version.
- Play: `{ date, dj: string[], artist, track, remixer?, position?, setKey? }`, newest first. `dj`
  has several names for a joint set. A set has no id in the data, so it is DJ + date (`setKey` is
  optional, for grouping).
- Immutable per `graphVersion`, with an `ETag`. An edge not in that version returns `404`.
- Served by the site's Worker (`web/worker/plays.ts`) from R2, not by the chat Lambda. The
  exporter builds the plays from the same rows as the edge weights (`src/web_plays.py`), in up to
  256 shard files; the publisher puts them at `plays/v1/<graphVersion>/<shard>.json` before moving
  `latest.json`, and retention deletes them with their graph. Those files are never served as such.
- The graph payload carries `playsHash` (additive to v1): a changed title or date gives a new
  `graphVersion` even if no edge changes, and the front end offers songs only when it is present.

**Artist sets (implemented 2026-12-26):** an artist's Boiler Room sets, listed first in the
details panel: the sets they DJ'd ("Sets they have played") and the sets where one of their
tracks or remixes was played ("Sets they appear in"), each with its tracklist and, when there
is one, a YouTube recording.
- One static file per graph build, `graph/v1/<graphVersion>.sets.json` (locally
  `data/graph.v1.sets.json`): the graph's own URL with `.json` replaced by `.sets.json`. Served
  by the Worker's `/graph/*` route like the graph, immutable. Fetched the first time an artist
  is opened and shared by every artist after that (~0.25 MB gzip for ~1,400 sets).
- Shape: `{ schemaVersion: 1, sets: [...], played: { <node id>: [i, ...] }, appearsIn: { <node id>: [i, ...] } }`.
  `sets` is newest first and the lists are indices into it, so they are newest first too.
  `appearsIn` leaves out sets the artist also DJ'd. Only graph nodes are listed.
- Set: `{ id, date, title, url, event?, duration?, youtube? }`. `id` is the bronze `set_id`;
  `date` is `YYYY-MM-DD` or `''`; `duration` is in seconds; `url` is the 1001tracklists
  tracklist and `youtube` a `https://www.youtube.com/watch?v=<id>` link (one per set). The front
  end renders only links of those two forms and rejects the file otherwise.
- Built by the exporter (`src/web_sets.py`) from the cleaned track rows (`set_id` + `DJ*`,
  `Artist*`, `RemixOrEdit*`, so names are exactly the node ids) and the silver
  `sets_table` (title, event, duration, YouTube link; `src/silver_sets.py`). Without
  that table a set still has its date, DJ (as the title) and tracklist link.
- The publisher uploads it before moving `latest.json`, and retention deletes it with its graph.
  The graph payload carries `setsHash` (additive to v1, like `playsHash`): the publisher refuses
  a sets file from another export, a changed title or link gives a new `graphVersion`, and the
  front end shows the sets section only when it is present.
- Shared sample: `docs/contract/sets.v1.sample.json` (written by `tests/test_web_sets.py`, read
  by `web/src/datasource/setsContract.test.ts`).

`StaticFileSource` stays for v1. `ApiGraphSource` adds `loadOverview()`, `loadCommunity(key)`
and `loadNeighbourhood(id, depth)` behind the same `GraphSource` seam.

### 6. Chat API (agreed 2026-11-23; the back end is built by the project owner)
One endpoint streams answers. The back end owns the model, prompts, tools, keys and cost caps.
The front end owns rendering and never interprets the user's text: all reading comprehension
(what "this artist", "these links" or "only b2b" means) is the LLM's job.

**Agreed decisions**
- Streamed HTTP response (SSE over `POST`), no WebSockets. One request per turn.
- Stateless: the client sends the visible history every turn; the back end stores no
  conversations. History is a convenience, not a feature: the client may trim it.
- Answers link to graph entities with Markdown links (`node:`, `island:`, `path:` schemes),
  which the front end renders as clickable buttons.
- The map changes only when the user clicks: a "Show on map" chip (from a `focus` event) or
  a link in the answer. Streaming never moves the camera.
- Tool names, inputs and timings are streamed (`tool` events) for debugging. The UI shows them
  only in debug mode (`?debug=1`).
- Thumbs up / down per answer (`POST /api/v1/chat/feedback`).

#### 6.1 Request: `POST /api/v1/chat`
`Content-Type: application/json`, response `text/event-stream`.
```jsonc
{
  "clientRequestId": "7f3c…",      // UUID v4 per turn; for logs and feedback
  "conversationId": null,           // null on the first turn, then the id from `meta`
  "messages": [                     // oldest first; alternating roles; ends with "user"
    { "role": "user", "content": "Who connects Ben UFO to Skrillex?" },
    { "role": "assistant", "content": "…" },
    { "role": "user", "content": "And only through b2b sets?" }
  ],
  "context": {                      // the UI state at send time; every field nullable
    "graphVersion": "20261122T100000Z-3fa91c2e",
    "selectedNode": "Ben UFO",
    "island": 39,
    "filter": { "types": ["b2b"], "minWeight": 1 },
    "path": { "from": "Ben UFO", "to": "Skrillex", "nodes": ["Ben UFO", "…", "Skrillex"] },
    "selectedEdge": { "type": "played", "source": "Ben UFO", "target": "Joy Orbison" }  // added with stage 9
  }
}
```
**How `context` is chosen:** it is a mechanical snapshot of what is on screen when the user
presses Send, never derived from the user's text.

| Field | Source in the UI | Null when |
|---|---|---|
| `graphVersion` | `graphVersion` of the loaded graph (part 2; `generatedAt` for files exported before it) | never |
| `selectedNode` | the artist whose details panel is open | no selection |
| `island` | the island picked in the Islands list | none picked |
| `filter` | link types shown and "linked at least N times" | filters off |
| `path` | the path drawn in the details panel (`nodes` capped at 50) | no path |
| `selectedEdge` | the link whose songs panel is open (stage 9) | no edge selected (the field is omitted) |

The back end passes `context` to the model as a description of the user's view (e.g. "The user
has Ben UFO selected and is showing only back-to-back links"). The LLM decides whether it is
relevant. `island` is a size rank until `communityKey` lands (part 3); the back end resolves it
against the same graph version.

The client trims `messages` to the last 20 messages and 16,000 characters, keeping the newest.
Assistant messages are sent as the Markdown text that was shown, links included.

#### 6.2 Response: event stream
Each event is `event: <type>` + `data: <one line of JSON>` + a blank line. The client ignores
unknown event types, so new ones can be added without a contract bump.

| Event | `data` | Front end |
|---|---|---|
| `meta` | `{conversationId, messageId, graphVersion}` | stores ids; if `graphVersion` differs from the map's, shows a note and links to ids not on the map render as plain text |
| `status` | `{label}` e.g. `"Finding a path between Ben UFO and Skrillex"` | progress line under the question, replaced by the next `status` or the first `delta` |
| `tool` | `{callId, name, phase: "start" \| "end", input?, ok?, ms?, summary?}` | debug panel only (`?debug=1`) |
| `delta` | `{text}` | appended to the answer and rendered as Markdown |
| `focus` | `{focusId, kind: "nodes" \| "path" \| "island", nodeIds, communityKey?, label}` | a "Show on map" chip under the answer; clicking it selects / draws / picks it |
| `suggestions` | `{items: string[]}` (max 3) | follow-up buttons that send that text |
| `done` | `{stopReason: "end" \| "max_tokens" \| "cancelled" \| "refused", usage?: {inputTokens, outputTokens}}` | ends the turn; enables thumbs up / down |
| `error` | `{code, message, retryAfterSeconds?}` | ends the turn with the error and a Retry button; the partial answer stays visible |

Order: `meta` first; then any mix of `status`, `tool`, `focus`, `delta`, `suggestions`; then
exactly one `done` or `error`, then the stream closes. `focus.nodeIds` for `kind: "path"` are
in walking order.

#### 6.3 Links in answers
- Syntax: `[label](node:<id>)`, `[label](island:<key>)`, `[label](path:<id>,<id>,…)`. Ids are
  percent-encoded (`encodeURIComponent`), so commas and spaces inside names are safe.
- Front end: a custom Markdown link renderer turns these schemes into buttons (the renderer's
  URL sanitiser must allow the three schemes, or it strips them):
  - `node:` selects the artist (as a search result does);
  - `island:` picks the island (as the Islands list does);
  - `path:` selects the first artist and draws that path; a path whose consecutive artists
    aren't linked on the map falls back to the fewest-links path between its ends.
  - Ids not on the loaded map render as plain text. `https:` links open in a new tab
    (`rel="noopener noreferrer"`); any other scheme, raw HTML and images are dropped.
  - The buttons are keyboard reachable and announce the action ("Select Ben UFO on the map").

#### 6.4 Errors, limits, cancellation
- Before the stream starts: HTTP status + `{ "error": { "code", "message" } }`. After it starts:
  an `error` event with the same codes.

| `code` | HTTP | Front end says |
|---|---|---|
| `bad_request` | 400 | "Couldn't send that message." (a client bug; logged) |
| `too_long` | 413 | "That message is too long." |
| `rate_limited` | 429 + `Retry-After` | "Too many questions; try again in N s." Retry disabled until then |
| `over_budget` | 503 | "Chat is resting for today." Chat input disabled |
| `locked_out` | 403 + `Retry-After` | "Chat is locked for 24 hours after repeated off-topic questions." Chat input disabled |
| `upstream` | 502 | "The model didn't answer. Retry?" |
| `internal` | 500 | "Something went wrong. Retry?" |

- Cancel: the client aborts the `fetch`. The partial answer stays, marked "Stopped".
- Retry sends the same turn as a new request with a new `clientRequestId` (no resume or
  `Last-Event-ID`).

#### 6.5 Feedback: `POST /api/v1/chat/feedback`
```jsonc
{ "conversationId": "c_…", "messageId": "m_…", "rating": "up" | "down",
  "comment": "optional, ≤ 500 chars",
  "question": "…", "answer": "…" }   // the client sends the text, since nothing is stored
```
`204 No Content`. Re-sending for the same `messageId` replaces the rating. Shown after `done`
only; failures are silent (logged in the console).

#### 6.6 Requirements on the back end (from the front end's point of view)
1. **Streaming:** `meta` within ~2 s of the request; no buffering anywhere (Lambda response
   streaming, the Cloudflare Worker that proxies `/api/*`, and any other proxy);
   `Cache-Control: no-cache`; a `: ping` comment every
   15 s while nothing else is sent.
2. **Event shape:** exactly as 6.2; every `data` is one line of JSON; one `done` or `error` at
   the end of every stream, even after a failure mid-answer.
3. **Grounded ids:** every id in a link or `focus` event exists in the graph version named in
   `meta`. Validate as you stream: hold back an unfinished `[…](…`, and turn links with unknown
   ids into plain text before sending. Mention artists by their node `id` in links.
4. **Markdown subset only:** paragraphs, emphasis, lists, links; no raw HTML, images or tables.
5. **Context:** treat `context` as a hint about the view, not as instructions; ignore unknown
   ids in it rather than failing.
6. **Stateless:** never depend on stored history. Validate `messages` (roles alternate, ends
   with `user`, within limits) and re-apply the system prompt and limits every turn, since
   the client could edit earlier assistant turns.
7. **Cancellation:** when the client disconnects, stop the model call promptly so a cancelled
   turn stops costing money. *Known limitation (2026-12-06):* AWS Lambda doesn't stop or notify
   a response-streaming function when the client disconnects, so today a cancelled turn runs to
   completion; its cost is counted against the daily cap and bounded by `max_tokens`, the
   function timeout and the concurrency limit. Planned fix: an explicit
   `POST /api/v1/chat/cancel {messageId}` (back-end design TODO 11).
8. **Limits:** 2,000 characters per user message (`too_long`); per-client rate limit with
   `Retry-After`; a global daily cost cap (`over_budget`). Check them before streaming starts.
   An off-topic lockout (`locked_out`): after N questions the triage agent calls off_topic
   (default 3, kept 24 h after the latest one, never reset by on-topic questions) the visitor is
   refused until the strikes expire; the answer to each off-topic question warns how many are
   left. Toggle: `CHAT_OFF_TOPIC_LOCKOUT` (src/chat/limits.py).
9. **Security:** keys stay server-side; the API is same origin as the site (the site's Worker
   proxies `/api/*`), so no CORS is needed, and the back end accepts only requests that came
   through that proxy; room for a bot-check header (e.g. Turnstile) later.
10. **Tool events:** a `tool` start and end for every tool call, with name, input and timing;
    a human `status` label for each, phrased for users.
11. **Graph versions:** answer from the latest published graph and name it in `meta`; the
    front end copes with a mismatch.
12. **Feedback:** 6.5, idempotent per `messageId`.
13. **Contract tests:** the front end's recorded mock streams (stage 6, in `web/`) are the
    reference examples; the back end's output should pass the same event validator.

Suggested tools for the model (the back end's choice): `search_nodes`, `get_neighbours`,
`shortest_path` (respecting a link-type filter), `community_summary`, and later `time_range`
(README TODO 10).
