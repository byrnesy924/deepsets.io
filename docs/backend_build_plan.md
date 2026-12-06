# Back-end build plan (built together)
Step-by-step plan for the cloud back end in [backend_deisgn.md](backend_deisgn.md). It is written
so the project owner learns data engineering and AWS by building it alongside the agent, not by
handing it off. Live document: tick steps off and add notes as we go.

## How we work together

### Roles
| Tag | Who | Does |
|---|---|---|
| **[You]** | Project owner | Owns the AWS account. Runs every command that creates, changes or deletes cloud resources (`terraform apply`, `destroy`, `aws s3 sync`, console clicks). Makes the decisions. |
| **[Agent]** | Claude | Drafts code, Terraform and tests; explains each concept the first time it appears; prepares the exact commands for you to run. Never applies, deploys or deletes. |
| **[Together]** | Both | Read `terraform plan` output line by line, decide, verify results, debug. |

### The loop for every step
1. **Why:** one or two sentences on the concept and why this choice.
2. **Plan:** inputs → action → outputs → how we'll verify.
3. **Do:** small, reviewable changes. The agent writes; you read before running.
4. **Check:** run the verification and look at the actual output together.
5. **Takeaway:** one line to remember, plus the alternative not chosen and its trade-off.

### Ground rules
- The agent explains each `terraform plan` before you apply it: what gets created, why, what
  it costs. Nothing is applied without the plan being read.
- No credentials in the repo, in chat, or in Terraform state. Short-lived SSO or OIDC sessions only.
- One small PR per phase (or per few steps), so every change is reviewable.
- **Teach-back:** at the end of each phase, you explain the phase in your own words
  (3–5 lines in the "Learning log" at the bottom). Gaps become the next session's first topic.
- If you want to go faster on a step, say "just do it": we skip Why and Takeaway, never Plan and Check.

### Session shape (about 1–2 hours)
1. Recap the last teach-back (5 min).
2. One to three steps from the current phase, using the loop above.
3. Tick the steps off here, write the learning log entry, commit.

---

## Phase 0: Account and guardrails ($0)
**Goal:** a secure AWS account that can't surprise you with a bill, and a working IaC setup.

**Progress:** 0.1–0.6 done 2026-11-29 (state bucket applied; bootstrap state migrated to S3). Account predates 2025 (legacy free tier: the
always-free offers apply; 12-month offers have expired).

**Concepts:** root user · IAM (users, roles, policies) · IAM Identity Center (SSO) · regions ·
AWS Budgets · tags · infrastructure as code (IaC) · Terraform state and locking.

| # | Step | Who |
|---|---|---|
| 0.1 | Create or secure the AWS account: MFA on root, delete any root access keys, set alternate contacts. From now on root is only for billing emergencies. | [You], agent explains why root is dangerous |
| 0.2 | Choose a home region near you. Note: the ACM certificate for a CloudFront custom domain must be in `us-east-1` regardless. | [Together] |
| 0.3 | Enable IAM Identity Center; create your admin user with MFA; `aws configure sso`; verify with `aws sts get-caller-identity`. | [You], agent walks through SSO vs IAM users |
| 0.4 | AWS Budgets: email alerts at $5 actual and $10 forecast. Turn on free-tier usage alerts and Cost Explorer. | [You] |
| 0.5 | Decide the IaC tool: Terraform (recommended: plain HCL (Terraform's config language), readable plans, transferable skill) or CDK. Record the decision below. | [Together] |
| 0.6 | Apply `infra/bootstrap/` (state bucket: versioned, public access blocked, encrypted, `prevent_destroy`; drafted 2026-11-26). Then migrate the bootstrap's own local state into the bucket (`init -migrate-state`). Later stacks (`infra/web/`, then chat and data) use the S3 backend with `use_lockfile = true` and `default_tags`. | [Together] review, [You] apply |
| 0.7 | Practice run: create a throwaway resource (e.g. an empty SSM parameter), read the plan, apply, change it, `destroy` it. Then bring the two console-made budgets (0.4) under Terraform with `import` blocks, replacing the duplicate in `infra/web/budget.tf`. | [Together] |

**Check:** `get-caller-identity` shows your SSO role, not root; the budget appears in Billing;
`terraform state list` works against the S3 backend.
**Done when:** you can explain what Terraform state is, why it's in S3, and how to tear down.

---

## Phase 1: Local pipeline changes (no AWS, $0)
**Goal:** all code for versioned, idempotent publishing, tested locally before any cloud resource.

**Progress:** 1.1 done 2026-11-29 (re-export on identical data gave the same `sha8`). 1.2 done 2026-11-29 (golden file; drift exercise done). 1.3 done 2026-11-29 (`src/silver.py`; silver added alongside the legacy parquet, unchanged data reuses the latest run, export falls back to the legacy file; re-clean is deterministic; input paths recorded relative to the repo). 1.3b done 2026-11-29 (`src/silver_quality.py`, 13 checks; real data: one warning, the Loods duplicate, TODO 10). 1.4 part A done 2026-11-30: `src/storage.py` (Local/S3 adapters + CDN, shared tests with moto), `src/graph_contract.py` (contract constants, version id, reader with invariant checks; shared by publish and chat), exporter writes `graph.v1.manifest.json`. Part B code done 2026-11-30: `src/publish_graph.py` (publish, rollback, pull-state, status; 12 tests incl. moto end to end). 1.4 done 2026-11-30: owner's failing-upload test passes; local publish of `20261130T185627Z-d423a3b3` (same content hash as 1.1); one command `src/refresh_web_graph.py`, runbook at the top of `docs/pipeline_map.md`. 1.5 covered by 1.4's moto tests. 1.6 done 2026-11-30: `StaticFileSource` detects and follows the pointer (relative `url`, graphVersion must match; no browser hash check); `data:sync` copies the local fake bucket; `npm run dev -- --mode published`. Phase 2 must build with `--mode published`.

**Concepts:** immutable artifacts · content hashing · idempotency (re-running changes nothing) ·
manifests and lineage · contract tests · `moto` (fake AWS for tests) · storage abstraction.

| # | Step | Who |
|---|---|---|
| 1.1 | Add `graphVersion` (`<compact UTC time>-<sha8>`, e.g. `20261123T100000Z-3fa91c2e`) to the exporter. Front end: optional when reading (tolerant reader), falls back to `generatedAt`. Contract change: `src/export_web_graph.py`, `web/src/datasource/contract.ts`, both docs together. | [Agent] writes, [You] review the hashing logic |
| 1.2 | Shared sample payload `docs/contract/graph.v1.sample.json`, validated by the Python and TypeScript test suites. | [Agent], [Together] break it on purpose to see both suites fail |
| 1.3 | Clean job writes `silver/cleaned_boiler_room_data/run=<runId>/data.parquet` + `_manifest.json` (locally under `data/processed/`). Touches legacy `src/main.py`: agree the exact change first. | [Together] design, [Agent] writes |
| 1.3b | Silver data-quality checks at clean time: row count vs. the previous run, nulls in key columns, duplicate sets; results in the silver manifest; a critical failure writes no run. | [Together] choose thresholds, [Agent] writes |
| 1.4 | `src/publish_graph.py`: one storage interface with two backends (local folder, S3). Steps: validate → upload graph → read back and check SHA-256 → upload layout state and manifest → write `latest.json`. Also: skip if hash unchanged, `rollback <graphVersion>`, retention (keep 10, never the current or previous). | [Together] design the interface, [Agent] writes, [You] write one of the tests |
| 1.5 | Tests with `moto`: happy path, unchanged data, failed upload leaves `latest.json` untouched, rollback, retention. | [Agent], [You] run them |
| 1.6 | Front end: `StaticFileSource` follows `latest.json` when `VITE_GRAPH_URL` points at a pointer. | [Agent] |
| 1.7 | End-to-end dry run: clean → export → publish to a local "fake bucket" folder; inspect the files; run again and see nothing republished. | [You] run, [Together] inspect |

**Check:** `uv run pytest tests/test_publish_graph.py`, front-end `npm test` pass; second run says "unchanged".
**Done when:** you can explain why `latest.json` is written last and why the hash excludes `generatedAt`.

---

## Phase 2: Storage and static hosting (~$0/month)
**Goal:** the site and graph live on the internet at `https://map.deepsets.io`; the layout state is backed up.

**Change of plan (2026-12-02):** AWS refused to verify the account for CloudFront (usage too
low). Serving moves to **Cloudflare** (free plan); everything else stays on AWS. Decided:
Workers static assets for the site, **R2** for the graph (S3-compatible: `publish_graph` reuses
`S3Storage`), one Worker so `/graph/*` is same origin (A1: no CORS, CSP unchanged), Cloudflare
DNS for `deepsets.io` (replaces Route 53). The AWS CloudFront draft is torn down (2.3); git keeps it.

**Concepts:** S3 buckets, keys, bucket policies · Block Public Access · versioning and
noncurrent versions · lifecycle rules · encryption at rest (SSE-S3) · DNS zones, nameservers and
delegation · edge caching and `Cache-Control` · Workers (code at the edge), bindings, static
assets · R2 and S3 API compatibility · scoped API tokens · free-tier limits and budget alerts.

**Free-tier safety:** Workers Free cannot bill: over 100,000 Worker requests/day returns error
1027 until midnight UTC (static asset requests are free and unlimited and don't run the Worker).
R2 is the only billable part (free: 10 GB-month, 10M reads, 1M writes; no egress fees); a
Cloudflare **budget alert** emails on any usage-based spend. The Worker caches graph files at the
edge so most visits never read R2.

| # | Step | Who |
|---|---|---|
| 2.1 | ✅ Private bucket in a new `infra/pipeline` stack (own state; later holds scraper/pipeline resources): HTTPS-only bucket policy, Block Public Access, versioning, SSE-S3, lifecycle (delete noncurrent versions after 90 days), `prevent_destroy` lifecycle guard. | [Agent] drafts, [Together] read plan, [You] apply |
| 2.2 | ✅ **Back up `layout_state.json` immediately** to `web-state/<current>/`. Upload it twice and list object versions to see versioning work. | [You] |
| 2.3 | ✅ Tear down the partial AWS `infra/web` apply (two empty buckets, OAC, headers policy): `terraform destroy`, then remove the stack. | [You] destroy, [Agent] removes files |
| 2.4 | ✅ Cloudflare account: MFA, payment method (needed to enable R2), **budget alert** (Billing → Billable Usage, $1), Terraform API token scoped to: Zone Edit + DNS Edit (account's zones), Workers R2 Storage Edit. | [You], [Agent] guides |
| 2.5 | ✅ `infra/edge` (Cloudflare provider, state in the same S3 bucket): zone `deepsets.io`, R2 bucket `boiler-room-graph`. (Done 2026-12-02: the token couldn't create zones or edit zone settings, so the zone was made in the dashboard and imported; Always Use HTTPS and min TLS 1.2 set by hand, recorded in `main.tf`.) Then switch nameservers at Porkbun (DNSSEC off first) and wait for the zone to go **active**. | [Agent] drafts, [Together] read plan, [You] apply and switch |
| 2.6 | ✅ Worker (`web/worker/`) + `web/wrangler.jsonc`: static assets from `dist/` (`.assetsignore` drops the local `data/` and `graph/` copies), `run_worker_first` for `/graph/*` only, R2 binding, edge cache for graph files, security headers via `_headers` generated from `web/security/headers.json`, custom domain `map.deepsets.io`. Test locally with `wrangler dev`. | [Agent] writes, [Together] review, [You] run |
| 2.7 | ✅ (first R2 publish `20261130T190432Z-d423a3b3`, 2026-12-02) `publish_graph --target s3` writes the graph to R2 (boto3 client with the R2 endpoint; no CDN invalidation needed) and state/manifest to the AWS private bucket. R2 API token scoped to the one bucket, Object Read & Write. | [Agent] writes + tests, [You] create the token |
| 2.8 | ✅ (2026-12-02, live at https://map.deepsets.io, `noindex` while pre-launch) First deploy: `npm run build -- --mode published`, `npm run deploy` (`wrangler deploy`); `uv run python -m src.refresh_web_graph --target s3`. | [You] |
| 2.9 | ✅ (2026-12-04) Verify: `curl.exe -sI` `latest.json` and the graph file (`cache-control`, `content-encoding`, `X-Graph-Cache: HIT` on the second request (set by the Worker), security headers); the R2 bucket has no public URL; the site draws the map. | [Together] |

**Pre-launch (2026-12-02):** every response carries `X-Robots-Tag: noindex, nofollow` and
`robots.txt` blocks `/graph/`. **At launch:** remove `robotsTag` in `web/security/securityHeaders.ts`
(keep the `/graph/` rule) and check 1001tracklists' terms on republishing derived data.

**Check:** `https://map.deepsets.io` draws the map; Cloudflare's billable usage shows $0; AWS Cost Explorer ~$0.
**Done when:** you can explain nameserver delegation, why the graph file is cached forever while `latest.json` isn't, why `/graph/*` runs the Worker but `/assets/*` doesn't, and what happens if the free tier is exceeded.

---

## Phase 3: Publishing automation (~$0)
**Goal:** publishing the graph and deploying the site run from GitHub Actions, not your laptop:
no stored AWS keys, Cloudflare tokens scoped to one job each, rollback rehearsed.

**Rewritten for Cloudflare (2026-12-04).** Two clouds, two ways for CI to prove who it is:
- **AWS (private bucket): OIDC, no stored key.** GitHub signs a short-lived token saying "this is
  repo X, environment `production`"; AWS trusts that signature and hands back credentials that
  expire within an hour. Nothing long-lived exists to leak.
- **Cloudflare (R2 graph, Worker): stored tokens.** Cloudflare doesn't accept GitHub's OIDC
  tokens, so CI holds API tokens as GitHub **secrets**. Damage from a leak is limited by: one
  token per job with the narrowest permissions, the `production` environment (only `main` can read
  its secrets; pull requests from forks never can), separate tokens from your laptop's (revoke one
  without the other), and a rotation date.

**Concepts:** OIDC federation · IAM trust policies vs permission policies · least privilege
(exact actions on exact ARNs and prefixes) · GitHub environments, secrets vs variables ·
token scoping and rotation · CloudTrail and Cloudflare audit logs · CI workflows.

**What CI gets (and nothing more):**

| Job | AWS (OIDC role) | Cloudflare (secret) |
|---|---|---|
| Publish graph | `publisher` role: list the private bucket under `silver/` and `web-state/`; get `silver/*` and `web-state/*`; put `web-state/*` | R2 token `ci-publish-graph`: Object Read & Write on `boiler-room-graph` only |
| Deploy site | none | API token `ci-deploy-site`: Workers Scripts Edit (+ whatever the custom domain needs; found with a dry run) |

| # | Step | Who |
|---|---|---|
| 3.1 | ✅ (2026-12-04) Terraform: GitHub OIDC identity provider in `infra/account` (one per AWS account). | [Agent] drafts, [Together] read the plan, [You] apply |
| 3.2 | ✅ (2026-12-04) Terraform: `publisher` role in `infra/pipeline`. Trust policy: only `repo:byrnesy924@89000131/deepsets.io@888311615:environment:production` (GitHub's `sub` includes the immutable owner and repo ids, found in CloudTrail 2026-12-04; repo renamed from Boiler-Room-Analytics), audience `sts.amazonaws.com`. Permission policy: the exact actions in the table above, on the private bucket's ARN and prefixes. | [Agent] drafts, [Together] read every statement, [You] apply |
| 3.3 | Cloudflare: create the two CI tokens (separate from the laptop ones). Note their expiry dates. | [You], [Agent] guides |
| 3.4 | GitHub: environment `production` (deployment branches: `main` only). **Secrets:** `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `CLOUDFLARE_API_TOKEN`. **Variables** (not secret): `AWS_PUBLISHER_ROLE_ARN`, `BRA_PRIVATE_BUCKET`, `BRA_PUBLIC_BUCKET`, `BRA_R2_ENDPOINT`, `CLOUDFLARE_ACCOUNT_ID`. | [You] |
| 3.5 | Upload the latest silver run to `silver/cleaned_boiler_room_data/run=<id>/` in the private bucket so CI has an input. | [You] |
| 3.6 | ✅ (2026-12-04; first run needed the `sub` fix in 3.2) Workflow `publish-graph.yml` (manual trigger; inputs `fresh_communities`, `relayout`): OIDC login → download the latest silver run → write the R2 keys to a temporary `[r2]` profile → `refresh_web_graph --skip-clean --target s3` (pulls the live layout state first). | [Agent] drafts, [Together] review, [You] run it |
| 3.7 | ✅ (2026-12-04) Rewrite the deploy job in `.github/workflows/web.yml`: after the quality gates pass on `main`, `npm run deploy` with `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`. Quality gates stay on every PR (no secrets needed). | [Agent] drafts, [You] push and watch it |
| 3.8 | ✅ 2026-12-04 (CloudTrail showed the refused `sub`; Cloudflare audit log shows `ci-deploy-site` as the deploy's actor). Find the evidence: the workflow's `AssumeRoleWithWebIdentity` event in CloudTrail (who, which repo, when), and the token use in Cloudflare's audit log. | [Together] |
| 3.9 | ✅ graph rollback rehearsed 2026-12-04 (A ⇄ `20261204T231540Z-bf20fa74`, site followed in ~1 min; directions in `docs/pipeline_map.md` D); old chunks still served after a deploy (200). Rehearse a rollback: `publish_graph --target s3 rollback <previous>`, watch the site follow within ~2 minutes, then roll forward. Check the old-chunk question from Phase 2 after the second CI deploy. | [You] |
| 3.10 | Calendar reminders: quarterly `--fresh-communities` run (TODO 1); rotate the Cloudflare tokens before they expire. | [You] |

**Check:** a workflow run publishes a new `graphVersion` (or `unchanged` with no data change); a
push to `main` deploys the site; a PR runs the checks without access to any secret.
**Done when:** you can explain what the trust policy allows, why the AWS side has no stored key
but the Cloudflare side does, and what limits the damage if a Cloudflare token leaks.

---

## Phase 4: Chat backend (~$0–2/month + LLM tokens, capped)
**Goal:** contract part 6 is live, streamed, grounded, and unable to overspend.

**Rewritten for Cloudflare (2026-12-04).** The chat stays an AWS Lambda (Python); the Worker at
map.deepsets.io passes `/api/*` through to it, so the browser talks to one origin.

```
browser ──POST /api/v1/chat──► Worker (map.deepsets.io) ──+ secret header + client IP──► Lambda Function URL
        ◄──── SSE stream, passed straight through ◄──────────────────────────────── (response streaming)
                                                                                     │ reads
                       map.deepsets.io/graph/v1/latest.json + version file (HTTPS) ◄─┘ the same graph the browser draws
                       DynamoDB (rate limit, daily spend, feedback) · SSM (LLM key, origin secret)
```

**Decided 2026-12-06:**
- **Python streaming: FastAPI + AWS Lambda Web Adapter** (your previous setup; the adapter's
  `examples/fastapi-response-streaming`). `StreamingResponse` with `text/event-stream`, the
  adapter in response-stream mode (`AWS_LWA_INVOKE_MODE=response_stream`), packaged as a zip with
  the adapter's Lambda layer (no container image, no ECR). The same app runs locally with
  `uvicorn`, so local tests exercise the deployed code.
- **LLM provider: deferred to the AI-engineering feature** (design doc TODO 11): Anthropic API
  (key in SSM) or Amazon Bedrock (IAM permission, no key; check model access and quotas on this
  account first). Phase 4's dummy core calls no LLM, so phase 4 provisions neither; the core
  interface hides the provider. Cost is driven far more by the model (Haiku vs Sonnet/Opus:
  20-40x) and prompt caching than by the provider.

**Decisions (proposed 2026-12-04, confirm in 4.1):**
- **Routing: the Worker proxies `/api/*`.** Same origin: no CORS, CSP `connect-src 'self'`
  unchanged, the Lambda's address never reaches the browser. (Alternative not chosen: the browser
  calls the Function URL directly; needs CORS and a CSP entry, and the Function URL would be
  callable by anyone, so the secret header couldn't be enforced.)
- **Only the Worker can call the Lambda:** it adds a shared secret header (a Worker secret, and
  an SSM parameter the Lambda reads); requests without it get 403. Rotatable like any token.
- **Client identity for rate limiting:** the Worker sets `X-Client-IP` from `CF-Connecting-IP`,
  overwriting anything the browser sent; the Lambda trusts it only alongside a valid secret, and
  stores only a hash.
- **The graph:** the Lambda fetches `latest.json` and the version file from
  `https://map.deepsets.io/graph/v1/` over HTTPS (public already: no credential, no IAM). The
  chat therefore reasons over exactly the file the browser renders (contract part 2's "mirrors
  the rendered graph"); it re-reads the 60 s pointer and keeps the version file in memory while
  warm. Extra chat-only data, if any, comes from the same export under the same graphVersion
  (private bucket, `s3:GetObject` on `web-state/*`).
- **Split of work:** phase 4 is the back end only. The chat core sits behind one Python
  interface; here it is a **dummy** (a thinking step, then "I don't know!"), so the whole path
  works and is tested end to end. The real core (LLM loop, tools, prompts, grounding) is a
  separate AI-engineering feature you build later, plugged into the same interface without
  changing the back end.

**Cost:** Lambda and DynamoDB on-demand fit the free tier at this traffic; one Worker request
per chat message. With the dummy core there are no LLM tokens; once the real core lands they
are the only real cost, capped three ways (provider monthly limit, DynamoDB daily cap, reserved
concurrency), all built in this phase.

**Concepts:** Lambda (runtime, handler, cold/warm start, memory, timeout, concurrency) ·
Function URLs and response streaming · SSE · reverse proxies and passing cancellation through ·
shared-secret origin protection · DynamoDB (partition keys, on-demand, TTL, conditional and
atomic updates) · SSM SecureString · Worker secrets · edge rate limiting.

| # | Step | Who |
|---|---|---|
| 4.1 | Agree the setup. **Python streaming:** FastAPI + Lambda Web Adapter (decided above). **The core interface:** e.g. `answer(request, graph, history) -> iterator of contract events` (6.x), plus how tools see the graph. **Contract testing:** the front end's event validator is TypeScript, so run the recorded mock streams and the deployed output through it (or port it to a Python test). Confirm the decisions above. | [Together] |
| 4.2 | ✅ 2026-12-06: `src/chat/` (app, request, graph, harness, links, events, core), 64 tests, contract stream fixtures in `docs/contract/chat-streams/` checked by `web/src/chat/contractStreams.test.ts`. Harness around a **stub core**, local first: request validation (6.6 #6, #8), graph loader (HTTPS, pointer refresh, graphVersion check), stream writer that holds back unfinished links and drops unknown ids (6.6 #3), `: ping` every 15 s, stop on client disconnect (6.6 #7). Tests replay the front end's recorded mock streams. | [Agent] writes, [You] review |
| 4.3 | ✅ 2026-12-06 (`src/chat/dummy_core.py` + test; streamed locally through uvicorn, 403 without the secret). **Dummy chat core** behind the 4.1 interface: streams a "thinking" step (`status`, e.g. `"Thinking…"`), then the answer `"I don't know!"` (`delta`), then `done` (`stopReason: "end"`). No LLM call, no tools: it proves the whole path and the contract. The real core (LLM loop, tools, prompts, grounding) is a separate feature, built later behind the same interface (design doc TODO 11). | [You] write it, [Agent] reviews |
| 4.4 | Decided 2026-12-06: table `deepsets-chat` (`infra/chat`; on-demand, TTL `expires_at`, request-rate ceiling, deletion protection), 5/min and 60/day per visitor, $1/day cap, client key = HMAC(origin secret, IP; IPv6 /64). Code: `src/chat/limits.py` (moto tests); how to change limits: `docs/pipeline_map.md` E. DynamoDB table design: one table, keys `rate#<clientHash>#<minute>`, `spend#<yyyy-mm-dd>`, `feedback#<messageId>`; TTL on rate rows. Walk through an atomic `ADD` with a condition, and why the client IP is hashed. | [Together] design, [Agent] drafts Terraform, [You] apply |
| 4.5 | Secrets in SSM, set by you so values never land in Terraform state: the origin secret (`aws ssm put-parameter --type SecureString`); the LLM key comes with the AI-engineering feature, if the provider is the Anthropic API. The same origin secret goes into the Worker: `npx wrangler secret put CHAT_ORIGIN_SECRET`, and into the GitHub `production` environment only if CI must set it. | [You] |
| 4.6 | Drafted 2026-12-06: `src/build_chat_lambda.py` → `build/chat-lambda.zip` (reproducible; arm64, Python 3.13, chat group only; boto3 from the runtime), `infra/chat/lambda.tf` (Lambda Web Adapter layer v30, role, 14-day logs, Function URL + the two public-access statements required since Oct 2025), limits as variables in `infra/chat/variables.tf`; the app reads the origin secret from SSM at start-up and serves `/healthz`. Terraform `infra/chat`: Lambda (packaged per 4.1) + Function URL (`RESPONSE_STREAM`, auth `NONE`, the handler rejects requests without the secret) + role (`ssm:GetParameter` on the origin-secret parameter, `dynamodb:UpdateItem`/`PutItem` on the table; no S3 unless 4.1 adds chat-only data; no LLM access yet: the AI-engineering feature adds either the LLM-key parameter or a Bedrock permission) + log group (14 days) + timeout and memory set explicitly. | [Agent] drafts, [Together] read plan, [You] apply |
| 4.7 | Pending 2026-12-06: the account's limit is 10 (AWS keeps 10 unreserved, so no reservation is possible); increase to 1000 requested in Service Quotas. Once approved: `terraform -chdir=infra/chat plan`/`apply` sets `max_concurrency` (5, `infra/chat/variables.tf`). Until then the account limit caps the chat at 10. Concurrency ceiling: reserved concurrency (e.g. 5). Accounts may have a quota of 10 with 10 kept unreserved, so request a (free) quota increase first if refused. | [You] |
| 4.8 | Drafted 2026-12-06: `web/worker/chatProxy.ts` (+ 9 tests); `run_worker_first` gains `/api/*`; the Function URL is a Worker **secret** `CHAT_ORIGIN` (not committed: direct calls would still use up Lambda concurrency), next to `CHAT_ORIGIN_SECRET`; the published build's chat uses `/api/v1`, and `npm run dev -- --mode published` proxies it to local uvicorn. Worker `/api/*` proxy: `run_worker_first` gains `/api/*`; POST (and OPTIONS) only, body size limit, never cached, adds the secret and `X-Client-IP`, strips spoofed copies, streams the body through, aborts the Lambda call when the visitor disconnects. Unit tests like `serveGraph`'s; `wrangler.jsonc` var `CHAT_ORIGIN` = the Function URL. Front end: `VITE_CHAT_URL=/api/v1` in the published build. | [Agent] writes, [Together] review, deployed by CI |
| 4.9 | ✅ 2026-12-06: streams through the Worker unbuffered, live output passes the front end's validator, direct Lambda calls refused (403), 429 with `Retry-After` at the 6th question. Disconnect: the app stops the core (checked locally), but Lambda doesn't stop or notify a streaming function when the client leaves (AWS-documented), so the turn completes and is counted; accepted for now, explicit cancel planned (design TODO 11). Fixed on the way: Worker secrets stored with a UTF-8 BOM by a PowerShell pipe (now stripped on both sides; secret rotated). Verify through map.deepsets.io with `curl -N`: `meta` within 2 s, pings, `done` at the end; the Function URL called directly returns 403; abort mid-stream and confirm in the logs that the model call stopped (6.6 #7); a stream that stays quiet survives through the Worker; hit the rate limit and see 429 with `Retry-After`. | [Together] |
| 4.10 | Spend caps: the daily cap mechanism (the dummy core reports a fixed fake token count, so the cap can be tested without an LLM); trigger `over_budget` with a tiny test cap. The provider's monthly limit is set with the AI-engineering feature. Optional: Cloudflare's free rate-limiting rule on `/api/*` (blocks floods before the Worker or the Lambda). | [You] |
| 4.11 | ✅ 2026-12-06 (deployed with `-var=max_concurrency=-1` while the quota is pending): `src/chat/feedback.py` (validation; PutItem `feedback#<messageId>`, replaced on re-send, kept a year, hashed visitor), own rate limit 10/min (`feedback_per_minute`), shared request checks in `app.py`; 12 tests. Feedback endpoint (6.5), idempotent per `messageId`, through the same proxy. | [Agent], [You] verify the item in DynamoDB |
| 4.12 | Added 2026-12-06: **the chat deploys from CI** (`.github/workflows/chat.yml`: tests + `terraform validate` on PRs; build, `plan`, `apply` on `infra/chat`, and a turn through the site on merge to `main`). Role `deepsets-chat-deployer` (OIDC, `infra/account/github_chat_deployer.tf`) manages only the chat stack; the chat Lambda's role wears the **permissions boundary** `deepsets-chat-boundary`, which CI is denied changing, so a compromised workflow can't give the Lambda more power. `max_concurrency` defaults to `-1` until the quota (4.7). | [Agent] drafts, [Together] read every statement, [You] apply `infra/account` then `infra/chat` locally once, set GitHub variables |

**Check:** the front end's chat works at map.deepsets.io against the deployed Lambda; the back
end's output passes the front end's event validator; the Function URL refuses direct calls.
**Done when:** you can explain where every dollar of chat cost comes from and which three things
cap it, and why a direct call to the Function URL fails.

---

## Phase 5: Observability and cost review (~$0)
**Goal:** you hear about failures and spend before they matter, on both clouds.

**Rewritten 2026-12-06** for the Cloudflare + AWS split. Two sources of signal:
- **AWS (the chat Lambda):** one structured log line per turn, which also produces two metrics
  (Embedded Metric Format), and CloudWatch alarms that email you.
- **End to end, including everything Cloudflare serves:** a scheduled GitHub Actions smoke
  check (site, graph, chat back end). A failed scheduled run emails you, which covers what
  Cloudflare's free plan can't alert on (Worker errors, an expired certificate, DNS, R2).
  Cloudflare's own money is already covered by its budget alert (Phase 2.4).

**Cost:** within free tiers: 10 custom metrics, 10 alarms, 1,000 SNS emails a month,
unlimited GitHub Actions minutes on a public repo. Logs are kept 14 days.

**Concepts:** structured logs · CloudWatch Logs Insights · metrics and the Embedded Metric
Format · alarms and their periods · SNS topics · synthetic (smoke) checks · cost allocation
tags.

| # | Step | Who |
|---|---|---|
| 5.1 | Built 2026-12-06: `src/chat/telemetry.py` (EMF line, printed to stdout), `run_turn(on_turn=…)` reports every turn however it ends (fixed on the way: a visitor leaving right after `meta` skipped the harness's cleanup), 7 tests. **One log line per turn** from the harness (JSON, Embedded Metric Format): `messageId`, `graphVersion`, `stopReason`, input/output tokens, cost (micro-$), duration, outcome (done / error / cancelled). No question or answer text, no IP: a debugging aid, kept 14 days (the per-answer analytics records were declined 2026-12-06). The same line yields metrics `Turns` and `CostMicros` in namespace `Deepsets/Chat`. | [Agent] writes + tests, [You] review |
| 5.2 | ✅ 2026-12-06 (`infra/account/alerts.tf`, `deepsets-alerts`; subscription confirmed, test email received). **Alerts topic** (SNS, email) in `infra/account` (account-wide; other stacks reuse it). Confirm the subscription email. | [Agent] drafts, [You] apply and confirm |
| 5.3 | ✅ 2026-12-06 applied: `infra/chat/alarms.tf` (errors, failed turns, throttles, spend); a third EMF metric `FailedTurns`, since Lambda's `Errors` can't see turns the app answers with an `error` event. **Chat alarms** in `infra/chat`: Lambda `Errors` > 0 (5 min); `Throttles` > 0 (the concurrency ceiling was hit); daily `CostMicros` > 80% of the cap (a one-day period, so you hear before chat rests). | [Agent] drafts, [Together] read the plan, [You] apply |
| 5.4 | ✅ Built 2026-12-06: `.github/workflows/smoke.yml` (every 6 h + manual with `base_url`), Worker route `GET /api/v1/healthz` → Lambda `/healthz` (+2 tests). GitHub disables schedules after 60 days without commits (it warns first). **Smoke check**: `.github/workflows/smoke.yml` every few hours: the site answers with its CSP header, `graph/v1/latest.json` resolves to a graph file, and the chat back end answers through the Worker (a new `GET /api/v1/healthz` passed to the Lambda's `/healthz`: no model call, no quota used). A failure emails you (GitHub notifies on failed scheduled runs; check your notification settings). | [Agent] drafts, [You] merge and watch the first run |
| 5.5 | ✅ 2026-12-06: smoke failure email; all 4 alarms delivered (forced ALARM + OK); a real `Errors` alarm from a broken `CHAT_CORE`, then fixed (warm instances kept answering 200 meanwhile: check logs, not one curl). `failed-turns` and `throttles` get real tests with the AI core and the concurrency quota. **Trigger each alert on purpose once**: an error (a deliberately broken `chat_core` value, applied and reverted), the spend alarm (a test data point via `aws cloudwatch put-metric-data`), throttles (parallel requests above the concurrency ceiling, once 4.7 is done), the smoke check (a run against a wrong URL). | [Together] |
| 5.6 | ✅ 2026-12-06: `infra/account/cost.tf` activates the `project` and `stack` cost allocation tags (Cost Explorer: group by `stack`); Cloudflare usage pages noted. **Cost visibility**: activate the `project` cost allocation tag in AWS Billing (tags don't appear in Cost Explorer until activated). Cloudflare: note where Billable Usage and Workers requests per day are shown. | [You] |
| 5.7 | ✅ 2026-12-06: four saved queries in `infra/chat/queries.tf` (turns and cost per day, slowest turns, failed turns, errors and tracebacks); linked from runbook section G. **Logs Insights query** for "turns and cost per day" (and slowest turns) from the 5.1 log line; saved in the console and in `docs/pipeline_map.md`. | [Together] |
| 5.8 | ✅ 2026-12-06: checklist in `docs/pipeline_map.md` section E ("Monthly: the 10-minute review"); calendar reminder set by you. **Monthly 10-minute review** (calendar reminder): AWS Cost Explorer by service and tag; Cloudflare Billable Usage and Workers requests (against 100k/day); the month's 👎 feedback (`feedback#` items); compare with this plan's estimates. | [You], recurring |

**Done when:** every alarm and the smoke check have fired once and reached your inbox, and you
can say where you'd look first for "the chat is down" and for "the chat is costing money".

---

## Phase 6: Later, only when needed
| Item | Approach | Trigger to start |
|---|---|---|
| Time filter (README TODO 10) | Precompute per-period edge weights as static files on the CDN; live endpoint only for arbitrary ranges | Front end starts the time filter |
| Tiered loading (contract part 5) | Precompute `overview.json` and `communities/<key>.json` as static files | Graph nears ~5 MB gzip |
| Automated export | S3 event on a new silver run → export Lambda container (ECR) | Refreshes more than monthly |
| Automated scraping | EventBridge schedule → crawler (see `docs/web_scraper_design.md`) | Manual scraping becomes a chore |
| Database | Postgres (smallest option) for bronze/silver/gold | A concrete query files can't answer |

---

## Teardown
Rewritten 2026-12-06 for the real layout: six Terraform stacks across two clouds, plus things
outside Terraform (the Worker, secrets, tokens, GitHub settings). **First, do you need to?** Idle,
everything here costs about $0 a month; a teardown is for leaving the project, not for saving
money. Taking only the chat or only the site offline is steps 1 or 2 alone.

**Order matters**: tear down in reverse order of dependence (chat → site → edge → pipeline →
account → bootstrap), and **stop the automation first**, or the next merge into `main` rebuilds
what you just removed. Run everything from the repo root with `$env:AWS_PROFILE = "bra-admin"`.

**0. Stop the automation, keep a copy of what can't be rebuilt**
- GitHub → Actions: **Disable workflow** on `web`, `chat`, `publish-graph` and `smoke`.
- Copy what you want to keep:
  `aws s3 sync s3://$(terraform -chdir=infra/pipeline output -raw private_bucket) ./teardown-backup/private`
  (silver runs, layout states, manifests) and the chat feedback:
  `aws dynamodb scan --table-name deepsets-chat --filter-expression "begins_with(pk, :f)" --expression-attribute-values '{\":f\":{\"S\":\"feedback#\"}}' > teardown-backup/feedback.json`.

**1. The chat (`infra/chat`)**
- The table has deletion protection on purpose: set `deletion_protection_enabled = false` in
  `infra/chat/main.tf`, `plan` + `apply`, then
  `terraform -chdir=infra/chat destroy "-var=max_concurrency=-1"`.
  Removes: Lambda, Function URL, role, log group, table, alarms, saved queries.
- Locally, not from CI (CI's role can't delete the function or the role, on purpose).
- By hand (never in Terraform): `aws ssm delete-parameter --name /deepsets/chat/origin-secret`;
  in `web/`: `npx wrangler secret delete CHAT_ORIGIN` and `... CHAT_ORIGIN_SECRET`.

**2. The site (the Worker, deployed by wrangler, not Terraform)**
- In `web/`: `npx wrangler delete` removes the Worker, its assets, and the `map.deepsets.io` route
  and DNS record. The site is offline from here.

**3. The edge (`infra/edge`, Cloudflare)**
- The R2 bucket must be empty before it can be deleted:
  `aws s3 rm s3://boiler-room-graph --recursive --profile r2 --endpoint-url $(terraform -chdir=infra/edge output -raw r2_endpoint)`.
- The zone has `prevent_destroy` (deleting it takes all of `deepsets.io` offline). To keep the
  domain on Cloudflare: `terraform -chdir=infra/edge state rm cloudflare_zone.deepsets` (Terraform
  forgets it, Cloudflare keeps it), then destroy. To leave Cloudflare entirely: first set the
  nameservers back to Porkbun's (Porkbun → Domain Management → Authoritative Nameservers), then
  lift the guard and destroy, or delete the zone in the dashboard. Zone settings set by hand go
  with the zone.
- Needs `CLOUDFLARE_API_TOKEN` (the `terraform-edge` token).

**4. The pipeline (`infra/pipeline`)**
- Removes the publisher role (CI publishing stops working) and the private bucket. The bucket has
  `prevent_destroy` and **versioning**: empty it including every old version (the S3 console's
  **Empty** button does both), then lift the guard (`prevent_destroy = false`) and destroy. Only
  after step 0's backup.

**5. The account (`infra/account`)**
- Removes the alerts topic, the GitHub OIDC provider (every GitHub → AWS login stops) and the
  cost allocation tags. **Keep the budgets**: free, and the reason you'd hear about anything left
  running. Leaving the budgets in place: `terraform -chdir=infra/account state rm` the two
  `aws_budgets_budget` resources first, then destroy.

**6. Credentials and settings outside Terraform**
- Cloudflare: delete the API tokens `terraform-edge`, `ci-deploy-site`, and the R2 tokens
  `publish-graph`, `ci-publish-graph`. Remove the `[r2]` profile from `~/.aws/credentials`.
- GitHub: Settings → Environments → delete `production` (its secrets and variables go with it).
- The concurrency quota request and the Cloudflare account itself cost nothing: leave them.

**7. Last, the state bucket (`infra/bootstrap`)**
- Every other stack's state lives in it, so it goes last, and only when nothing else is left.
  Follow its file header: move its own state back to local (comment out the backend block,
  `init -migrate-state`), empty the bucket including old versions, set `prevent_destroy = false`,
  then `terraform -chdir=infra/bootstrap destroy`.

**8. Check nothing is left**
```powershell
"eu-west-2","us-east-1" | ForEach-Object { aws resourcegroupstaggingapi get-resources --region $_ --tag-filters Key=project,Values=boiler-room-analytics --query "ResourceTagMappingList[].ResourceARN" }
```
Expect empty lists (budgets aren't listed by this API). AWS Cost Explorer should show $0 within a
few days, and Cloudflare's Billable Usage $0.

## Decisions
| Decision | Options | Recommendation | Status |
|---|---|---|---|
| IaC tool (0.5) | Terraform, CDK | Terraform | **decided 2026-11-26: Terraform** |
| Home region (0.2) | `eu-west-2`, `us-east-1` | nearest region | **decided 2026-11-29: `eu-west-2` (London)**; a `us-east-1` provider alias only for Cost Explorer (`infra/account/cost.tf`) |
| Chat language (4.1) | TypeScript, Python + Web Adapter | TypeScript | **decided 2026-11-26: Python** (owner has shipped Lambda response streaming in Python before) |
| Custom domain (2.7) | yes, no | later | **decided 2026-11-30: `map.deepsets.io`** (Cloudflare DNS since 2026-12-02) |
| Hosting (2) | CloudFront, Cloudflare | CloudFront | **decided 2026-12-02: Cloudflare** (AWS wouldn't verify the account for CloudFront) |

## Learning log
One entry per phase, in your own words: what we built, why, and one thing that surprised you.

- Phase 0:
  - Security: root access is break glass only, configured an IAM user for the project.
  - Budgets: only alert, never spend. 
  - Terraform interacts with the AWS by allowing code to create, import, update, or destroy, etc. AWS resources
  - A .tf file holds the desired state for the AWS infrastructure. Using terraform plan shows the changes (creates, imports, edits, destroy, replace)
    - The state lives in S3, and is versioned, so its not tied to a machine.
  - running terraform apply applies the changes in the plan to the infrastructure
  - replace is the most risky operation - look for those in the plan and stop if any are undesirable.

Phase 1:
Define and implement the graph journey from raw data to published graph. The published graph is versioned, checked, and repeatable.
Before:
- Raw csv -> clean into parquet -> (export) convert to JSON -> copy onto the web
Now:
- Idempotency: running the publishing steps on the same graph produces the same graph, which can be validated
- Raw csv -> clean and quality checks -> silver layer with runID. Old data is not overwritten, it is immutable.
- export graph with Version and manifest; graph has a content hash and file hash
- publish the graph to an endpoint (graph/v1/<graph_version>.json + latest.json)
- Browser follows the latest.json (its a pointer) and will get the most recent graph
Single command for these steps: `src/refresh_web_graph.py` 

- Manifest records lineage

Phase 2:
- Couldn't use cloudfront with AWS, so went with Cloud flare
- Replaced original Porkbun DNS with Cloud flare edge node
- Set up R2 DB instead of S3 for Cloud flare
- Set up workers on cloudflare - get graph from back end to load for the user
  - Worker runs on /graph/\*, but not on /assets/\*
- Latest.json has a pointer that is cached in the browser for 60s (so on refresh it is always refreshed by the user)
  - Cloudflare caching of the graph is 1 year (edge node cache)

Phase 3:
- OpenID Connect (OIDC) = Authorisation method built on top of OAuth2
- Built CI/CD Pipeline with Github actions --> AWS trusts Github Action using OICD rather than having a key (currently using a key on my laptop)
- Github creates a key for only 60 mins, and only from the main branch from this repo --> Need to merge request into main in order to work
- Adding the IDs rather than repo name also makes it unique --> cant be created again by a second repo or stolen repo name/account
- Cloudflare has to use a bearer token --> secret

Phase 4:
- Put a secret in Cloudfront that workers use to access AWS and initate the lambda; 403 on any other request
- Used FastAPI for response streaming lambda --> see chat documentation and folder

Phase 5:
- Billing and observability, plus health of the website
- When chat fails, see section G of pipeline_map.md (contains command to diagnose each step in the chain)
- When website goes live / is integrating or want to update graph or infrastructure, also use pipeline_map.md