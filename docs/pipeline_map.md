# Pipeline map: from scraped pages to the map in the browser
How data moves through the repository, stage by stage: the command, the code, what it reads,
every file it writes, and which checks run. Companion to `docs/backend_deisgn.md` (design) and
`docs/backend_build_plan.md` (build steps). **Status** marks what exists today vs. what a later
plan step adds.

## Runbook: preview, publish the graph, deploy the site
From the repo root, in PowerShell, unless a step says `cd web`. Three separate things:

| I want to… | Section | Touches production? |
|---|---|---|
| Scrape new or updated tracklists into bronze (locally or on AWS) | S. Scrape | No (bronze only; silver is a separate, guarded step) |
| Look at new data, new communities or a new layout before anyone else sees it | A. Preview locally | No (reads the live layout state only) |
| Put a new graph live at map.deepsets.io | B. Publish the graph | Yes |
| Put a new version of the website live | C. Deploy the site | Yes |
| Undo a graph or a site change (or redo it) | D. Roll back | Yes |
| Refresh communities, rotate tokens, change chat limits | E. Regular upkeep | Yes |
| Put a new version of the chat back end live | F. Deploy the chat Lambda | Yes |
| Find out why the chat is broken | G. Diagnose a broken chat | No (test requests; each chat turn counts toward your own rate limit) |
| Run and debug the chat back end on this machine | H. Develop the chat locally | No (local files only) |

The graph and the site are independent: publishing a graph never redeploys the site, and a site
deploy never changes the graph.

### S. Scrape tracklists into bronze
Bronze is the raw landing zone (Stage 1 below). Scraping never touches silver or the live map.

**Locally** (writes `data/raw/bronze/`; at most 100 requests a run by default, ~20 min at the polite delay):
```powershell
uv run python -m src.scrapers.cli run --platform all --dry-run          # what would be fetched; 1 request per station
uv run python -m src.scrapers.cli run --platform BoilerRoom             # one station, budget 100 requests
uv run python -m src.scrapers.cli run --platform Mixmag HOR --budget 20 # budget shared by the two
uv run python -m src.scrapers.cli reparse --platform BoilerRoom         # after a parser change: no requests
```
Each run prints `Run <runId>: committed` (or `NOT committed`, with the failing check in
`bronze/runs/…/run=<runId>/quality.json`). Stations: `BoilerRoom`, `Mixmag` (Mixmag Lab), `HOR`,
`ADE`, `TheLotRadio`, `KioskRadio` (`src/scrapers/platforms.py`). Supplementary sites run
separately: `uv run python -m src.scrapers.ryser_run`, `uv run python -m src.scrapers.brizm_run`.

**On AWS** (stage 4; writes `s3://<private-bucket>/bronze/`). Build, then plan and apply:
```powershell
uv run python -m src.build_scraper_lambda                                # build/scraper-lambda.zip
terraform -chdir=infra/pipeline plan "-out=pipeline.tfplan"
terraform -chdir=infra/pipeline apply pipeline.tfplan
$sm = terraform -chdir=infra/pipeline output -raw scraper_state_machine_arn
aws stepfunctions start-execution --state-machine-arn $sm --input '{\"platforms\": [\"BoilerRoom\"], \"budget\": 6}'
```
`budget` = requests to 1001tracklists for the whole execution, listings included, shared across
`platforms` (default 100; anonymously the site answers ~48 set pages per visitor, then refuses
for hours, so a run stops there and alerts: expected until an account is allowed).
The run stops at the first access-limit answer (401/206/429), commits what it fetched, skips the
remaining platforms and fails the execution as the alert (`SiteLimitReached`).
Why did a run fail or take long? The per-page fetch timeline (outcome x HTTP status, blocks
of failures, pages per hour; from the run's `_work/fetch/` files, so it works on uncommitted runs
too; no requests to the site):
```powershell
$bucket = terraform -chdir=infra/pipeline output -raw private_bucket
uv run python -m src.scrapers.fetch_timeline --s3 $bucket --run-id <runId> --platform BoilerRoom
```
Watch it in the Step Functions console (each step's input and output) or
`aws logs tail /aws/lambda/deepsets-scraper-fetch --follow`. The daily schedule
(`deepsets-scraper-daily`, 03:00 London, budget 100) is **on** since 2026-12-14
(`scraper_schedule_enabled`, default `true`; set `false` to pause). A failed execution emails `deepsets-alerts`.

**The account cookie** (1001tracklists agreed, 2026-12-10). Copy the whole `Cookie` request
header of a tracklist page while logged in (Edge F12 → Network → the page's *document* request →
Request Headers). Treat it like a password: never in the repo, a chat or a logged command.
- Locally: `TRACKLISTS_COOKIE=<value>` in this checkout's `.env` (gitignored). `run` says
  `Logged in (account cookie)`; `--anonymous` leaves it out.
- On AWS: an SSM SecureString, created and renewed by hand (Terraform only knows its name, so
  the value never reaches the state file). From the `.env`, without printing it:
```powershell
$line = Select-String -Path .env -Pattern '^TRACKLISTS_COOKIE=' | Select-Object -First 1
$cookie = $line.Line.Split('=', 2)[1].Trim().Trim('"')
aws ssm put-parameter --name /deepsets/scraper/1001tracklists-cookie --type SecureString --overwrite --value $cookie
Remove-Variable cookie, line
```
  Lambdas read it on a cold start; a missing parameter means anonymous. A `SiteLimitReached`
  alert that says "the account cookie was sent, so it has probably expired" means: log in
  again, copy the new header, update `.env` and the parameter.

**Recover an uncommitted run's good pages** (no requests; e.g. a run that failed on
`fetch_success_rate`): commits the run's `ok` pages as a new run.
```powershell
uv run python -m src.scrapers.cli recover --platform BoilerRoom --run-id <runId> --s3 $bucket
```

**Backfill** (plan in the scraper design, stage 4 "Backfill"): the daily schedule *is* the
backfill, up to 100 requests a day (~50 pages before the site's limit, logged in or not).
`scraper_platforms` is `["BoilerRoom"]` until its backfill is done; then add the others (the
list is in the variable's comment) and plan/apply.
```powershell
$bucket = terraform -chdir=infra/pipeline output -raw private_bucket
# once: local 1001tracklists bronze -> S3 (immutable keys; no --delete)
aws s3 sync data/raw/bronze/html/site=1001tracklists "s3://$bucket/bronze/html/site=1001tracklists"
aws s3 sync data/raw/bronze/runs/site=1001tracklists "s3://$bucket/bronze/runs/site=1001tracklists"
uv run python -m src.check_bronze_clean --s3 $bucket --platform BoilerRoom   # now and then
```
Don't run the local scraper on a day the schedule runs: the site's allowance is per visitor.

**Bronze → silver** is deliberate, never automatic:
```powershell
uv run python -m src.check_bronze_clean                      # parse, clean, silver checks, graph build: writes nothing
uv run python -m src.check_bronze_clean --s3 <bucket>        # the same on the S3 bronze the AWS scraper wrote
uv run python -m src.main --raw-source bronze --write-silver # only after the check passes
uv run python -m src.main --raw-source bronze --s3 <bucket> --write-silver  # the same from S3 bronze
uv run python -m src.refresh_web_graph --raw-source bronze --s3 <bucket> --write-silver  # same silver (no Graphistry), then export + local publish
```
**On GitHub:** Actions → **build-silver** → Run workflow (on `main`). It runs the check, writes the
silver runs (the track table, then `sets_table`; the job fails if either is missing), and uploads
them to the private bucket (data first, manifest last); then run
**publish-graph**. Role: `boiler-room-silver-builder` (`infra/pipeline/github_silver_builder.tf`).
Until the backfill reaches the legacy CSV's size, the check fails `row_count_drop` on purpose.

### A. Preview locally (nothing goes live)
Everything below writes only to your laptop: `data/processed/` and the local fake bucket
`data/processed/publish/`. It does not scrape, and does not run the legacy genre download or
Graphistry plot (`src.main` does those).

**1. New tracklists?** Clean them into a new silver run (with the data-quality checks):
```powershell
uv run python -m src.refresh_web_graph --no-publish          # clean → silver → export; stops before publishing
```
No new data: skip this step.

**2. Start from what is live**, so the preview shows exactly how the live map would change
(read-only; needs the `--target s3` settings below):
```powershell
uv run python -m src.publish_graph --target s3 pull-state     # live layout state → data/processed/web/
```

**3. Export and publish to the local fake bucket**, with the change you want to check:
```powershell
uv run python -m src.refresh_web_graph --skip-clean                       # new data, same communities and layout
uv run python -m src.refresh_web_graph --skip-clean --fresh-communities   # recompute communities (every few months, TODO 1)
uv run python -m src.refresh_web_graph --skip-clean --relayout            # fresh communities AND positions: the map moves
```
Note the `graphVersion` it prints (`<time>-<sha8>`) and the stability line (how many artists
kept their island).

**4. Look at it**, loaded the way production loads it (through `latest.json`):
```powershell
cd web; npm run data:sync; npm run dev -- --mode published      # http://localhost:5173
npm run worker:dev                                               # optional: the real Worker + headers, http://localhost:8787
```
(`worker:dev` reads a simulated R2: load the files into it first, see backend build plan step 2.6.)

Not happy? Change the flags and repeat step 3; production is untouched. Happy? Go to B.

### B. Publish the graph (goes live within about 2 minutes)
**Normal way: GitHub.** Actions → **publish-graph** → Run workflow (on `main`), ticking the
same boxes you previewed with (`fresh_communities`, `relayout`). It downloads the latest silver
run from the private bucket, pulls the live layout state, exports, and publishes. The run's
Summary shows what is live.
- New data must reach the private bucket first (the workflow only sees what's there):
  `aws s3 sync data/processed/silver "s3://$env:BRA_PRIVATE_BUCKET/silver/" --exclude "*.tmp"`
- The export is deterministic: same silver run + same live state + same flags gives the same
  data, so the `<sha8>` in the Summary matches your preview's. If it differs, something changed
  in between (stop and compare before trusting it).

**Laptop way** (publishes exactly the files you previewed; use when CI is unavailable):
```powershell
uv run python -m src.publish_graph --target s3 publish
```

Either way: unchanged data ends with `unchanged` (nothing written). A bad graph? See D.

### C. Deploy the site (goes live immediately)
**Preview first:** `cd web; npm run dev` (fast, with hot reload) or `npm run worker:dev` (the
production build behind the real Worker and headers).

**Normal way: GitHub.** Merge a pull request into `main`. `.github/workflows/web.yml` runs the
checks (typecheck, lint, tests, build, bundle budget, Playwright + axe), then deploys with
`npm run deploy` and smoke-tests the live headers. Pull requests run the checks only.

**Laptop way:** `cd web; npm run deploy` (builds with `--mode published`, then `wrangler deploy`;
needs `npx wrangler login`). Undo a deploy: see D.

**Check the new version is live:**
```powershell
cd web; npx wrangler deployments list | Select-Object -First 12; cd ..   # newest entry: a minute ago (CI's token, or your login)
curl.exe -sI https://map.deepsets.io/ | Select-String "HTTP/|content-security-policy"
curl.exe -s https://map.deepsets.io/api/v1/healthz                       # {"ok":true}: the Worker reaches the chat Lambda
```
Then hard-reload the site (Ctrl+F5) so the browser fetches the new `index.html`, and look for the
change you shipped. Chat broken afterwards: section G.

### D. Roll back (and forward)
Rehearsed 2026-12-04 (backend build plan, step 3.9): the site followed in about a minute.

**The graph.** A rollback only moves the pointer `graph/v1/latest.json` to an older version;
version files are immutable and the last 10 are kept (never the live or the previous one), so it
is instant and can be repeated in either direction. Needs the `--target s3` settings below.
```powershell
uv run python -m src.publish_graph --target s3 status                       # kept versions, which is live
uv run python -m src.publish_graph --target s3 rollback <older graphVersion> # back
uv run python -m src.publish_graph --target s3 rollback <newer graphVersion> # forward again: same command
```
Watch the site follow (expect the switch within ~60 s; a browser reload may take up to another 60 s):
```powershell
1..8 | ForEach-Object { (Get-Date -Format T) + "  " + (curl.exe -s https://map.deepsets.io/graph/v1/latest.json | ConvertFrom-Json).graphVersion; Start-Sleep 20 }
```
- Rollback only offers versions that still have their layout state (`hasState: true` in `status`).
- The next publish warm-starts from whatever is live after the rollback (`pull-state` follows
  the pointer), so the map continues from the version you rolled back to.
- A rolled-back-from version stays kept until retention removes it, so rolling forward works
  later too.

**The site.** Each deploy is a Worker version; wrangler can switch back to an earlier one:
```powershell
cd web
npx wrangler deployments list        # recent deploys and their version ids
npx wrangler rollback                # back to the previous version (asks for a reason)
npx wrangler rollback <version-id>   # to a specific version, also forwards again
```
A site rollback is undone by the next deploy (any merge into `main`): fix the code, or revert the
commit, before merging again. Graph and site roll back independently.

### E. Regular upkeep
**Monthly: the 10-minute review** (backend build plan 5.8; first working day of the month).
Compare with the estimates in `docs/backend_build_plan.md` (each phase's cost line).
1. **AWS money:** Billing → Cost Explorer → the saved report "deepsets by stack" (group by tag
   `stack`), last month. Expect cents; anything over $1 has a reason you should be able to name.
2. **Cloudflare money:** Manage Account → Billing → Billable Usage. Expect $0.
3. **Cloudflare free limits:** Workers & Pages → `boiler-room-map` → Metrics (busiest day vs.
   100,000 requests; errors near 0); R2 → Overview (storage, reads, writes vs. the free tier).
4. **The chat:** CloudWatch → Logs Insights → `deepsets-chat/turns-and-cost-per-day` (14 days
   kept) and the `deepsets-chat-*` alarm history (anything that fired and why).
5. **What people thought:** the month's 👎 ratings:
   `aws dynamodb scan --table-name deepsets-chat --filter-expression "begins_with(pk, :f) and rating = :d" --expression-attribute-values '{\":f\":{\"S\":\"feedback#\"},\":d\":{\"S\":\"down\"}}' --query "Items[].[created_at.S,question.S]" --output table`
6. **Still on?** The `smoke` workflow ran this month (Actions → smoke; GitHub pauses schedules
   after 60 days without commits) and no token expires within the next month (credential table
   below).

**Every few months: fresh communities** (TODO 1). Communities otherwise only grow from the
previous ones. Preview first (A, step 3 with `--fresh-communities`), then publish (B, tick
`fresh_communities`).

**Before a token expires: rotate it.** Every credential the project uses:

| Credential | Where it lives | Used by | Expires |
|---|---|---|---|
| AWS: SSO session `bra-admin` | your laptop | you | hours; `aws sso login --profile bra-admin` |
| AWS: `boiler-room-publisher` role | nothing stored (OIDC) | publish-graph | one hour per run; no rotation |
| Cloudflare `ci-deploy-site` | GitHub secret `CLOUDFLARE_API_TOKEN` | web.yml deploy | its TTL end date |
| Cloudflare R2 `ci-publish-graph` | GitHub secrets `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | publish-graph | its TTL end date |
| Cloudflare R2 `publish-graph` | laptop, `[r2]` in `~/.aws/credentials` | laptop publishes | its TTL, if set |
| Cloudflare `terraform-edge` | your password manager | `infra/edge` | its TTL, if set |
| wrangler login | laptop | laptop deploys | refreshes itself; `npx wrangler login` |

Rotate with **new, swap, check, delete**, so nothing is ever without a working credential:
1. **New:** create a token with the same permissions (Cloudflare dashboard) and a new end date.
   Rolling the old token is quicker, but check its end date afterwards: rolling changes the
   value, not necessarily the expiry.
2. **Swap:** replace the value where it lives (GitHub: Settings → Environments → `production` →
   the secret → Update; laptop: `aws configure --profile r2`).
3. **Check:** run what uses it: publish-graph (expect `unchanged`), or re-run the last `web`
   deploy, or `terraform -chdir=infra/edge plan` (expect No changes).
4. **Delete** the old token in Cloudflare.

A token found in a log, a commit or a chat: delete it first, then create the new one.

**Piping a secret into a CLI on Windows PowerShell 5.1:** run
`$OutputEncoding = New-Object System.Text.UTF8Encoding $false` first. Otherwise PowerShell may
prefix the piped text with an invisible UTF-8 byte-order mark (bytes `EF BB BF`), and the stored
secret silently differs from the real one (2026-12-06: it broke `CHAT_ORIGIN_SECRET` and
`CHAT_ORIGIN`; the symptom was an immediate 502 `upstream` from the Worker).

**Rotating the chat origin secret** (shared by the Worker and the Lambda): new value into SSM
(`aws ssm put-parameter --name /deepsets/chat/origin-secret --type SecureString --value $s
--overwrite`) and into the Worker (`$s | npx wrangler secret put CHAT_ORIGIN_SECRET`, from `web/`),
then restart the Lambda, which reads it once at cold start
(`aws lambda update-function-configuration --function-name deepsets-chat --description "..."`).
Rate-limit counters restart too (the secret keys the visitor hash): harmless.

**Chat limits** (decided 2026-12-06: 5 questions a minute and 60 a day per visitor, $1 a day for
all model use). They are environment variables on the chat Lambda, read at start-up by
`LimitSettings.from_env()` in `src/chat/limits.py` (defaults there):

| Variable | Default | Meaning |
|---|---|---|
| `CHAT_RATE_PER_MINUTE` | 5 | questions per visitor per minute (then 429 with `Retry-After`) |
| `CHAT_RATE_PER_DAY` | 60 | questions per visitor per UTC day |
| `CHAT_FEEDBACK_PER_MINUTE` | 10 | thumbs up / down per visitor per minute (own counter) |
| `CHAT_DAILY_CAP_USD` | 1.00 | all visitors together, per UTC day (then 503 `over_budget`) |
| `CHAT_PRICE_INPUT_PER_MTOK` / `CHAT_PRICE_OUTPUT_PER_MTOK` | 0.10 / 0.50 | the model's $ per million tokens, to price usage; set to the real model's when one is chosen |

To change one: edit the variable's `default` in `infra/chat/variables.tf` (`rate_per_minute`,
`rate_per_day`, `feedback_per_minute`, `daily_cap_usd`, `price_input_per_mtok`, `price_output_per_mtok`, and
`max_concurrency`: chats running at once, default 5), then
`terraform -chdir=infra/chat plan` and `apply`; the next cold start picks it up. Don't change it in the AWS console:
Terraform would put it back. A "visitor" is a keyed hash of the IP (IPv6: its /64), never the
IP itself. Today's spend, in micro-dollars:
`aws dynamodb get-item --table-name deepsets-chat --key '{\"pk\":{\"S\":\"spend#YYYYMMDD\"}}'`.

### F. Deploy the chat Lambda (goes live at once)
The chat back end is `src/chat/` (FastAPI) on AWS Lambda, reached only through the Worker's
`/api/*` proxy.

**Normal way: GitHub.** Merge a pull request into `main` that touches the chat (`src/chat/`,
`infra/chat/`, `pyproject.toml`/`uv.lock`, ...). `.github/workflows/chat.yml` runs the chat tests,
`terraform fmt`/`validate`, then builds the package, `terraform plan` (shown in the run's
Summary) and `apply` on `infra/chat`, and checks a turn through the site. Code, limits
(`infra/chat/variables.tf`), alarms and queries all deploy this way. Pull requests run the
checks only. CI's role can't change the chat Lambda's permissions boundary: widening what the
Lambda may do (e.g. LLM access) is a local apply of `infra/account` first.

**Laptop way** (the fallback, and for `infra/account` changes), from the repo root:

**Preview first:** `uv run pytest tests/test_chat_*.py`, then run it locally (section H).

```powershell
uv run python -m src.build_chat_lambda                 # build/chat-lambda.zip (same code -> same hash)
terraform -chdir=infra/chat plan "-out=chat.tfplan"    # code change: source_code_hash; limits: environment
terraform -chdir=infra/chat apply "chat.tfplan"
curl.exe -N -H "Content-Type: application/json" --data "@tests/fixtures/chat_request.json" https://map.deepsets.io/api/v1/chat
```
- `max_concurrency` defaults to `-1` (no reservation) until the Lambda concurrency quota is
  raised (backend build plan 4.7); then set it to 5 in `infra/chat/variables.tf` and merge.
- **Is the live Lambda the code in the repo?** Build, then plan: `No changes` means yes (the zip
  is reproducible, so the same code gives the same `source_code_hash`). A `source_code_hash`
  change with no code change means an earlier apply used a stale zip (e.g. code edited, apply run
  without rebuilding): apply to bring it in line. When it was last deployed:
  `aws lambda get-function --function-name deepsets-chat --query "Configuration.[LastModified,CodeSha256]"`.
- After an apply, check it end to end: `curl.exe -s https://map.deepsets.io/api/v1/healthz`, the
  chat `curl` above, and `aws logs tail /aws/lambda/deepsets-chat --since 5m --filter-pattern '"chat_turn"'`.
- Logs: `aws logs tail /aws/lambda/deepsets-chat --since 30m` (kept 14 days); the Worker side:
  `cd web; npx wrangler tail --format pretty`.
- Undo: rebuild from the previous commit (`git checkout <commit> -- src/chat`) and apply again;
  the zip is reproducible, so it is byte for byte the old package.
- The Worker secrets `CHAT_ORIGIN` / `CHAT_ORIGIN_SECRET` stay as they are; change them only when
  the Function URL changes or the secret is rotated (section E).
- **The chat's artists, sets and tracklists (with genres)** are three gold tables in the private
  bucket, `gold/chat/tables.v1/` (`src/export_chat_tables.py`). build-silver writes them
  automatically after the genre tables, so there is nothing to upload by hand; by hand:
  `uv run python -m src.export_chat_tables --bucket $env:BRA_PRIVATE_BUCKET`. They follow the
  newest silver, so they can be ahead of the map until publish-graph runs. Until they first
  exist the chat reads the older single file below.
- **The older single file** (`gold/chat/sets.v1/`, sets and tracklists without genres).
  After publishing a graph from a **new silver run** (section B), upload the matching file, or
  the chat answers about the old sets:
  `uv run python -m src.export_chat_sets --bucket $env:BRA_PRIVATE_BUCKET` (prints the silver
  run and set count; unchanged silver uploads nothing). The Lambda picks it up within 15 minutes;
  check with `aws logs tail /aws/lambda/deepsets-chat --since 20m --filter-pattern '"set lists"'`.

### H. Develop the chat locally
The same app the Lambda runs (`src.chat.app:create_default_app`, with the Lambda's environment
variables), reading local mirrors of the live stores instead of R2 and S3
(`src/chat_local.py`). Nothing leaves the machine.

```powershell
# once per new silver run: the local data (mirrors of the graph bucket and the private bucket)
uv run python -m src.publish_graph publish     # graph -> data/processed/publish/public/
uv run python -m src.export_chat_tables        # chat tables -> data/processed/publish/private/

uv run python -m src.chat_local serve          # API on http://localhost:8000, reloads on save
uv run python -m src.chat_local ask            # second terminal: a conversation (empty line quits)
uv run python -m src.chat_local ask "Who is Ben UFO linked to?" --node "Ben UFO"   # one question
```
- **Breakpoints:** VS Code → Run and Debug → **Chat API (local, debug)** (one process, no
  reload: restart after an edit), then ask from a terminal or **Chat: ask (conversation)**.
- **With the site:** `cd web; npm run dev -- --mode published`; Vite forwards `/api` to `:8000`
  with the local secret `dev`, so the chat panel talks to your local back end.
- **Options:** `serve --core my.module:MyCore` (or `CHAT_CORE`) swaps the dummy core;
  `serve --graph live` uses the live site's graph instead of the local publish; `ask --island 3`
  sends an island as the context; `ask -v` also prints `meta` events.
- The server log shows what it loaded: `loaded graph <graphVersion>` and
  `loaded set lists <version> from silver run=<runId> (<n> sets)`.
- **Not like Lambda:** no DynamoDB (rate limits, the spend cap and feedback storage are off;
  set `CHAT_TABLE` to use the real table), no Lambda Web Adapter (it only passes HTTP through),
  and your Python: `uv run --python 3.13 python -m src.chat_local serve` matches the runtime.
  Memory and the 120 s timeout are only tested once deployed (section F).

### G. Diagnose a broken chat (find which link fails)
The chain: **browser → Worker (`map.deepsets.io/api/*`) → Lambda Function URL → FastAPI app →
graph (`/graph/v1/`) + DynamoDB limits**. Test the links in order, from the repo root; the first
one that fails is where the break is. Set once: `$env:AWS_PROFILE = "bra-admin"`.

**1. Is the site (and the Worker) up?**
```powershell
curl.exe -sI https://map.deepsets.io/ | Select-String "HTTP/|content-security-policy"
```
`200` + the CSP header: Cloudflare, DNS, the certificate and the Worker's assets are fine.

**2. Is the chat back end reachable through the Worker?** (no model, no quota; the smoke check
runs this every 6 hours)
```powershell
curl.exe -s https://map.deepsets.io/api/v1/healthz       # {"ok":true}
```

**3. A full turn through the Worker, timed:**
```powershell
curl.exe -s -o NUL -w "status %{http_code} after %{time_total}s`n" -H "Content-Type: application/json" --data "@tests/fixtures/chat_request.json" https://map.deepsets.io/api/v1/chat
curl.exe -N -H "Content-Type: application/json" --data "@tests/fixtures/chat_request.json" https://map.deepsets.io/api/v1/chat
```
Healthy: `200`, then `meta` … `done`, events arriving as they are produced (not all at once).

**4. Split the chain: the Lambda directly, with the secret** (bypasses the Worker entirely):
```powershell
$url = terraform -chdir=infra/chat output -raw function_url
$s = aws ssm get-parameter --name /deepsets/chat/origin-secret --with-decryption --query Parameter.Value --output text
curl.exe -N -H "X-Origin-Secret: $s" -H "Content-Type: application/json" --data "@tests/fixtures/chat_request.json" "${url}api/v1/chat"
Remove-Variable s
curl.exe -s -o NUL -w "without the secret: %{http_code}`n" -X POST "${url}api/v1/chat"     # 403 = reachable and guarded
```
- Step 4 streams but step 3 doesn't: the break is **between the Worker and the Lambda** (step 6).
- Step 4 fails too: the break is **in the Lambda** (step 5).

**5. The Lambda's side: its logs** (kept 14 days):
```powershell
aws logs tail /aws/lambda/deepsets-chat --since 30m                                  # everything
aws logs tail /aws/lambda/deepsets-chat --since 30m --filter-pattern '"chat_turn"'   # one line per turn (5.1)
aws lambda get-function --function-name deepsets-chat --query "Configuration.[State,LastUpdateStatus]"
aws cloudwatch describe-alarms --alarm-name-prefix deepsets-chat --query "MetricAlarms[].[AlarmName,StateValue]" --output table
```
Or, in the console: **CloudWatch → Logs Insights → Saved queries → `deepsets-chat/…`**
(`errors-and-tracebacks`, `failed-turns`, `slowest-turns`, `turns-and-cost-per-day`; defined in
`infra/chat/queries.tf`; they see the last 14 days).
Look for `Traceback`, `ModuleNotFoundError` (a bad `CHAT_CORE` or package), `no graph available`
(the graph fetch failed), `couldn't record chat spend` (DynamoDB). Fix the code or setting and
redeploy (section F), or rebuild the previous commit to undo.

**6. The Worker's side: its secrets and its log**
```powershell
cd web; npx wrangler secret list; cd ..      # CHAT_ORIGIN and CHAT_ORIGIN_SECRET must both be listed
```
Watch the Worker while you repeat step 3 in another terminal. **Its warnings can print header
values, the secret included**, so filter the output and never paste it anywhere unredacted:
```powershell
cd web; npx wrangler tail --format pretty | ForEach-Object { ($_ -replace '[0-9a-fA-F]{32,}', '<redacted>') -replace 'raw bytes: "[^"]*"', 'raw bytes: <redacted>' }
```
`chat proxy: request to <host> failed: …` names the host the Worker tried: if it isn't
`<id>.lambda-url.eu-west-2.on.aws`, re-set `CHAT_ORIGIN` **by pasting it at the prompt**
(`npx wrangler secret put CHAT_ORIGIN`, value from
`terraform -chdir=infra/chat output -raw function_url`).

**What each symptom means**

| Symptom (site or step 3) | Where | Fix |
|---|---|---|
| `502` "The chat service didn't answer." in **under a second** | Worker can't send to the Lambda: bad `CHAT_ORIGIN`, or a secret with a hidden BOM (section E) | Step 6: re-set the secret(s) by pasting; rotate if a secret was printed |
| `502` "Chat is not configured." | A Worker secret is missing | `npx wrangler secret put CHAT_ORIGIN` / `CHAT_ORIGIN_SECRET` |
| `403` through the site | The Worker's secret ≠ the Lambda's (SSM) | Rotate both (section E), restart the Lambda |
| `502`/`500` from step 4 too | The Lambda itself | Step 5 (logs), then redeploy or undo (section F) |
| `502` "The map data couldn't be loaded." | The Lambda can't read the live graph | `curl.exe -s https://map.deepsets.io/graph/v1/latest.json`; publish or roll back the graph (B, D) |
| `429` with `Retry-After` | Per-visitor limit (5/min, 60/day) | Wait; limits in section E |
| `503` `over_budget` / "Chat is resting for today." | The daily cap was reached | Today's spend: section E; it resets at midnight UTC |
| Answer arrives all at once at the end | Something is buffering the stream | Compare step 3 with step 4 to see which side buffers |
| The chat answers with canned example replies | The site was built without `--mode published` (mock chat) | Redeploy the site (section C) |
| An `ALARM` email (`deepsets-chat-*`) or a failed `smoke` run | The alarm's description, or the failed step, names the failure | Start at step 5 (alarm) or the matching step above (smoke) |

### Step by step (same code; useful when one step needs a rerun or a flag)
| Step | Command | Check |
|---|---|---|
| Clean → silver | `uv run python -m src.main` (also genres, Graphistry) | prints `Silver run=… (written\|unchanged, reused)` and any quality warnings |
| Pull live state (Phase 3+) | `uv run python -m src.publish_graph --target s3 pull-state` | `layout state of <gv> -> …` |
| Export | `uv run python -m src.export_web_graph [--silver-run <id>] [--fresh-communities] [--relayout]` | prints `graphVersion` and the stability line |
| Publish | `uv run python -m src.publish_graph publish` | `published: <gv>` or `unchanged` |
| What's live | `uv run python -m src.publish_graph status` | `live` and every kept version with `hasState: true` |
| Roll back | `uv run python -m src.publish_graph rollback <graphVersion>` | `rolled back to …` |
| Front end | `cd web; npm run data:sync; npm run dev -- --mode published` | the map loads; the chat's graph version is the live one |

**`--target s3` settings.** `--target s3` reads and writes the real buckets: public files on
Cloudflare R2, private ones on AWS S3 (`pull-state` and `status` only read). Set, once per
terminal (values from `terraform output`):

```powershell
$env:AWS_PROFILE        = "bra-admin"                                         # private bucket (AWS SSO)
$env:BRA_PRIVATE_BUCKET = terraform -chdir=infra/pipeline output -raw private_bucket
$env:BRA_PUBLIC_BUCKET  = terraform -chdir=infra/edge output -raw graph_bucket
$env:BRA_R2_ENDPOINT    = terraform -chdir=infra/edge output -raw r2_endpoint
# R2 keys: profile [r2] in ~/.aws/credentials (override with BRA_R2_PROFILE)
```

The site picks up a new graph within about 2 minutes (`latest.json` is cached for 60 s at the
edge, then up to 60 s in the browser).

## Mind map
```mermaid
mindmap
  root((Boiler Room pipeline))
    0 Hand-maintained inputs
      src/resources/no_split_names.txt
      src/resources/artist_merge_overrides.json
      versioned by git, recorded as gitCommit
    1 Bronze = raw
      Scrape: src/scrapers
        discover: 1 listing request per station
        plan: recheck rules, cap 150
        fetch: 1 page per 10 s
        commit: parse, quality, manifest
        local CLI or Lambda + Step Functions
      Writes bronze/html and bronze/runs
        sets, set_links, tracklists
        set_index, fetch_log
      Track processor: tracks_parsed
      Rule: immutable, never enriched
      Legacy CSV still feeds silver
    2 Silver = clean facts
      uv run python -m src.main
      clean_data: split names, merge artists
      silver_quality checks first
      write_silver_run
        run=runId/data.parquet
        run=runId/_manifest.json last
      write_sets_run, from bronze only
        sets_table: one row per set, DJ, platform, YouTube
      Legacy side outputs
        cleaned_boiler_room_data.parquet
        FuzzyMatching.csv, preprocessed_br_data.csv
        genres, Graphistry: not on the web path
    3 Pull state
      publish_graph pull-state
      private web-state/gv/layout_state.json
      to data/processed/web/layout_state.json
    4 Gold = the web graph
      uv run python -m src.export_web_graph
      edges, Leiden communities, island layout
      Writes
        graph.v1.json with graphVersion
        graph.v1.sets.json, artist sets
        graph.v1.manifest.json
        layout_state.json
    5 Publish
      publish_graph publish
      invariant checks, skip if unchanged
      public graph/v1/gv.json and gv.sets.json, then latest.json
      private web-state/gv
      rollback, retention
    6 Front end
      latest.json, then the graph file
      parseGraphPayload validator
      Sigma.js draws, no compute
    7 Chat Lambda
      loads the graph latest.json names
      answers name graphVersion
```

The thread through all of it is **lineage**: the browser shows a `graphVersion` → its graph
manifest names the silver `runId` → the silver manifest names the raw file and its SHA-256 →
the raw file came from a scrape. Any map can be traced back to the exact input and code. From
bronze, the chain continues: the silver manifest lists every bronze `_manifest.json` it read →
each names its `gitCommit`, parser version and counts → each `sets` row names the exact stored
page (`source_html_key`) it was parsed from.

---

## Terms
| Term | Meaning here |
|---|---|
| **Invariant** | A rule that must hold for *every* valid artifact, whatever the data: "node ids are unique", "every edge end is a node", "the `sha8` in `graphVersion` equals the content hash". If one fails, the file is broken, not just unusual. |
| **Golden file** | A saved, reviewed copy of the expected output (`docs/contract/graph.v1.sample.json`). A test regenerates the output and compares it with the file; any difference fails until someone deliberately regenerates it and reviews the diff. Also called a snapshot test. |
| **Exporter** | The code that *produces* the graph file: `src/export_web_graph.py`. It is the writer side of the contract. |
| **Validator** | The code that *checks* a file before trusting it: `parseGraphPayload` in `web/src/datasource/contract.ts` (in the browser), and the publish checks in `src/publish_graph.py` (before upload). The reader side of the contract. |
| **Commit marker** | A file written last (`_manifest.json`, `latest.json`) whose presence means "everything before me is complete". Readers ignore anything without it. |
| **Idempotent** | Running a step again with the same input changes nothing: identical silver data reuses the latest run; an identical graph is not republished. |
| **Content hash** | A hash of the data's meaning, ignoring timestamps (silver `contentSha256`, graph `sha8`). Different from a **file hash** (`dataSha256`, `latest.json` `sha256`), which checks the exact bytes arrived intact. |
| **Warm start** | Starting communities and layout from the previous run's state, so a refresh moves the map as little as the data allows. |
| **Pointer** | `latest.json`: a tiny file naming the current graph. Changing it is how a new graph goes live, and how a rollback happens. |

---

## Stage 0: hand-maintained inputs (exists)
Version-controlled files that change how cleaning behaves:
- `src/resources/no_split_names.txt`: names containing `&`, `and`, `x` or `B2B` that must not be
  split into two artists.
- `src/resources/artist_merge_overrides.json`: `{"never": [...], "always": [...]}` corrections
  to the fuzzy artist matching.

They are code, not data: their effect on a silver run is captured by `gitCommit` in its manifest.

## Stage 1: bronze / raw (exists since 2026-12-06; design in `docs/web_scraper_design.md`)
**Purpose:** keep exactly what the sources said, so every later stage can be rebuilt from it.
Commands: runbook S above.

**How a run works** (the same three steps locally and on AWS, `src/scrapers/cli.py`):

```mermaid
flowchart LR
  L["listing request<br/>POST /ajax/get_data.php<br/>count=10,000,000"] --> P
  B[(earlier runs:<br/>sets + set_index)] --> P
  P["plan_step<br/>recheck rules, cap 150"] -->|plan.json| F
  F["fetch_step x N<br/>1 page / 10 s"] -->|"bronze/html (gz)<br/>_work/fetch/NNNNN.json"| C
  C["commit_step<br/>parse, quality"] -->|pass| M["tables + _manifest.json<br/>(run visible)"]
  C -->|fail| Q["quality.json only<br/>(run invisible)"]
```

1. **Discover** (`sites/onethousandone.py: discover`): one POST to the station's listing
   (`source_id` from `platforms.py`) returns every set: id, title, date, "IDed/total"
   counts, link (title link, or the row's `onclick` `/tracklist/…` path). Sets found earlier
   but never fetched (the backlog) are added.
2. **Plan** (`recheck.py`): each set gets fetch / refetch / skip. New sets first (newest
   first), then sets whose listing counts changed, then recent sets weekly, and sets with
   unidentified tracks every 30 days (< 1 year old) or 180 days (1–3 years); complete or
   frozen sets are skipped. At most 150 fetches per run; the rest are `over_cap` and come up
   next run. Writes `set_index.parquet` and `_work/plan.json`.
3. **Fetch** (`http.py: PoliteClient`): honest User-Agent, robots.txt, ≥ 8 s between requests,
   back-off on 429/5xx. Each page is stored gzipped and never overwritten; bot-check pages are
   not stored. 5 bot-check pages or 403s in a row stop the run.
4. **Commit**: parse every stored page (`parse`: DJ, date, links, one row per track with raw
   text, artist links and ID status), run the bronze checks (`quality.py`), write the tables,
   then `_manifest.json` last. A run without a manifest is invisible to every reader.

**Where it runs:** laptop (`data/raw/bronze/`) or AWS (`s3://<private-bucket>/bronze/`):
EventBridge Scheduler → Step Functions (`deepsets-scraper`: a Map over stations, one at a time;
per station `Plan` → loop `Wait 10 s` → `Fetch` → `Commit`) → three Lambdas
(`deepsets-scraper-plan|fetch|commit`, one package). Terraform: `infra/pipeline/scraper.tf`.

**Layout** (`bronze_store.py`; the full contract is in the scraper design):

| Key | What |
|---|---|
| `bronze/html/site=<site>/set_id=<id>/fetched=<ts>.html.gz` | every fetched page, immutable |
| `bronze/runs/site=<site>/platform=<station>/run=<runId>/set_index.parquet` | the listing and the plan's decision per set |
| `…/fetch_log.parquet` | every request: status, outcome, page key, SHA-256 |
| `…/sets.parquet` | one row per set: `set_id`, `platform`, `set_url`, DJ, date, counts, lineage |
| `…/set_links.parquet` | YouTube / SoundCloud / Mixcloud / 1001.tl links |
| `…/tracklists.parquet` | one row per track: `(set_id, track_position)`, raw text, artists, ID status |
| `…/quality.json`, `…/_manifest.json` | checks; commit marker (written last) |
| `…/_work/` | step-to-step state (plan, per-page fetch rows) |

- **Current view:** the newest fetch of each set across committed runs (`current_view`).
- **Track processor** (`src/scrapers/track_parser.py`): splits each raw track string into
  artists, featured artists, title, remixers, remix type and labels, with a confidence;
  `data/processed/tracks_parsed.parquet`.
- **Supplementary sites:** ryser.id and Brizm land in the same layout (`site=ryser`,
  `site=brizm`); private, not yet used by silver.
- **Legacy (still the silver input until the backfill):**
  `data/raw/1001_tracklist_set_lists.csv`, `1001_tracklist_htmls/` (the script that wrote them
  was deleted 2026-12-14, with the rest of `src/data_crawlers/`).

**Rules:** immutable (pages are never overwritten), never enriched (no genres, no communities).

## Stage 2: silver, the cleaned facts (exists since step 1.3)
**Purpose:** one clean, deduplicated, typed table of set lists that every product can reuse.

- **Command:** `uv run python -m src.main` (optionally `--raw-source <path or s3:// URI>`, or
  `--raw-source bronze --write-silver`; check bronze first with `src.check_bronze_clean`).
- **From bronze:** `load_bronze_set_lists` maps bronze to the legacy columns; the track
  processor's high/medium parses replace the regex split (`apply_parsed_tracks`): artist
  columns are main artists only; `FeaturedArtists` keeps "ft." names for display (never
  nodes); unreleased "ID - ID" rows stay (no artist, so no node) and are marked by `id_status`.
- **Code path:** `load_raw_tracklists` (`src/utils/data_loading.py`) → `clean_data`
  (`src/clean_br_data.py`: split multi-artist names, fuzzy-merge artist spellings) →
  `write_silver_run` (`src/silver.py`).
- **Writes (the silver output, used by the web path):**
  - `data/processed/silver/cleaned_boiler_room_data/run=<runId>/data.parquet`: the table
    (about 14k rows today).
  - `.../run=<runId>/_manifest.json`, written last and atomically (temp file, then rename):
    `runId`, `table`, `rows`, `columns`, `contentSha256` (data meaning), `dataSha256` (file
    bytes), `inputs` (raw file path relative to the repo, size, SHA-256), `gitCommit`,
    `gitDirty` (uncommitted changes under `src/`).
  - With `--raw-source bronze` (`src.main`, or `src.refresh_web_graph` in the build-silver
    workflow, which uploads it with the track table), also
    `data/processed/silver/sets_table/run=<runId>/`: one row per set of the track table
    (`DJ`, `platform`, title, event, duration, one YouTube link; `src/silver_sets.py`).
    The exporter turns it into the artist sets file (`graph.v1.sets.json`, `src/web_sets.py`).
  - If the cleaned data equals the latest run's (`contentSha256`), nothing is written and the
    latest run is reused.
- **Also writes (legacy, kept for the other scripts; not on the web path):**
  `data/processed/preprocessed_br_data.csv` (before fuzzy matching),
  `data/processed/FuzzyMatching.csv` (similar artist pairs for review),
  `Images/histogram_of_similarity_values.png` and `tail_of_histogram.png`,
  `data/processed/cleaned_boiler_room_data.csv` and `.parquet`.
- **Then the legacy pipeline continues** (unchanged, live APIs): Discogs/Spotify genres with
  checkpoint caches (`data/processed/*_cache.json`) → `cleaned_boiler_room_data_with_genre.parquet`;
  `network_analytics` → a Graphistry plot (a URL, nothing local); `main.log`.
- **Where later:** `s3://<private-bucket>/silver/…` (same keys), uploaded with `aws s3 sync`
  (plan step 3.2); run folders never change, so syncing is safe.
- **Checks (`src/silver_quality.py`, step 1.3b), before anything is written:**
  - critical (no run written): required columns; not empty; rows fell > 50% vs. the previous
    run; nulls in `DJ`, `DJ0`, `Date`, `Number`; `Date` not ISO; `Number` < 1; `Artist0` null > 1%
    (rows marked as unreleased IDs don't count).
  - warn (run written, listed in the console): rows changed > 20%; `TrackName` null > 5%;
    duplicate `(DJ, Date, Number)` rows, with the affected sets.
  - Every result is stored in the manifest's `quality` block, with `previousRunId`.
  - Today: one warning, the Loods 2018-09-15 duplicate (TODO 10 in `backend_deisgn.md`).

## Stage 3: pull the published layout state (exists since step 1.4; used from Phase 3)
**Purpose:** the export must warm-start from the state of the graph that is *actually live*,
not whatever happens to be on the machine running it (a CI runner starts empty).

- **Command:** `uv run python -m src.publish_graph pull-state [--target local|s3]`.
- **Reads:** public `graph/v1/latest.json` → its `graphVersion` → private
  `web-state/<graphVersion>/layout_state.json`.
- **Writes:** `data/processed/web/layout_state.json`; a different local file is kept as
  `layout_state.json.bak` first.
- Locally, until something is published, the existing local `layout_state.json` is used.

## Stage 4: gold, the web graph (exists; manifest added in step 1.4)
**Purpose:** turn silver facts into one product: positions, islands and sizes for the map.

- **Command:** `uv run python -m src.export_web_graph [--silver-run <runId>]
  [--fresh-communities] [--relayout]`.
- **Code path:**
  1. Input: latest committed silver run (`latest_silver_run`), or the one named; the legacy
     parquet only if no run exists yet (with a warning).
  2. Edges: `create_edglist` (`src/network_analytics.py`): played / remixed / collab / b2b,
     with weights.
  3. Communities: warm-started Leiden (`src/web_communities.py`), from the previous
     `layout_state.json` unless `--fresh-communities`/`--relayout`.
  4. Layout: `StableCommunityLayout` (`src/web_layout.py`): islands keep their places;
     positions scaled to [-1000, 1000]; node sizes from weighted degree.
  5. Payload: contract v1 with `graphVersion = <compact UTC time>-<sha8>`
     (`content_hash`, `graph_version`), including `playsHash` and `setsHash`.
  6. Artist sets (`src/web_sets.py`): each node's sets as DJ (`played`) and as a played artist
     or remixer (`appearsIn`), with details from the latest silver `sets_table` run if any.
- **Writes:**
  - `data/processed/web/graph.v1.json`: compact JSON, about 2.8 MB (0.45 MB gzip).
  - `data/processed/web/layout_state.json`: overwritten with the new state (island keys,
    positions) for the next warm start. **The one file that can't be rebuilt.**
  - `data/processed/web/graph.v1.sets.json`: the artist sets (contract part 5, "Artist sets"),
    about 0.25 MB gzip; removed when the input has no `set_id` (legacy CSV).
  - `data/processed/web/plays/<shard>.json`: the edge plays (contract part 5, "Edge plays").
  - `data/processed/web/graph.v1.manifest.json` (step 1.4): `graphVersion`, `schemaVersion`,
    silver `runId` and `setsRunId`, flags used, node/edge counts, the stability line, `gitCommit`.
- **Prints:** the stability line, e.g. "69/69 islands kept; 6785/6785 core nodes unmoved".
- **Checks:** none at run time; correctness comes from unit tests and the golden file
  (`tests/test_export_web_graph.py`).

## Stage 5: publish (exists since step 1.4)
**Purpose:** make a new graph live safely: never a pointer to a missing or broken file, never a
pointless republish.

- **Command:** `uv run python -m src.publish_graph publish --target local` (Phase 1) or
  `--target s3` (Phase 3; bucket names and distribution id from environment variables).
- **Code:** `src/publish_graph.py` (the steps) on `src/storage.py` (`LocalStorage`,
  `S3Storage`) and a `Cdn` (no-op locally, CloudFront in AWS). The checks in step 1 live in
  `src/graph_contract.py` (parse plus invariants), shared with the chat Lambda's loader.
- **Steps, in order:**
  1. **Invariant checks** on the three files from stage 4: `schemaVersion` known; `sha8` in
     `graphVersion` equals `content_hash` of the payload (the file wasn't edited); node ids
     unique and non-empty; every edge end is a node. Any failure: stop, nothing uploaded.
  2. **Skip if unchanged:** if `latest.json` exists and its `sha8` equals ours, stop.
  3. **Upload the graph** to public `graph/v1/<graphVersion>.json`
     (`Cache-Control: public, max-age=31536000, immutable`); read it back; compare SHA-256.
     Then the edge plays (`plays/v1/<graphVersion>/<shard>.json`) and the artist sets
     (`graph/v1/<graphVersion>.sets.json`), same cache policy.
  4. **Upload the state** to private `web-state/<graphVersion>/layout_state.json` and
     `manifest.json` (the stage 4 manifest plus the file's `sha256`, `publishedAt` and
     `previousGraphVersion`).
  5. **Move the pointer:** public `graph/v1/latest.json` =
     `{"graphVersion", "url": "<graphVersion>.json", "sha256"}` (`max-age=60`), then
     invalidate `/graph/v1/latest.json` in CloudFront. `url` is relative to the pointer.
  6. **Retention:** delete graph files beyond the newest 10 (with their plays and sets files),
     never the one `latest.json` names.
- **Writes locally** (the "fake buckets"):
  `data/processed/publish/public/graph/v1/<graphVersion>.json`, `.../graph/v1/latest.json`,
  `data/processed/publish/private/web-state/<graphVersion>/layout_state.json`, `.../manifest.json`.
- **In AWS:** the same keys in `s3://<public-bucket>/` and `s3://<private-bucket>/`.
- **Other commands:** `rollback <graphVersion>` (rewrite the pointer to an older file that
  still exists and has a stored layout state), `status` (what is live, what is kept).
- **Before step 1 can run:** the manifest's `graphVersion` must equal the graph's (the three
  files come from one export), the plays and sets files must match the graph's `playsHash` and
  `setsHash`, and the layout state must be valid JSON.

## Stage 6: the front end (exists; follows the pointer since step 1.6)
**Purpose:** download a finished file and draw it. No edges, communities or positions are
computed in the browser.

- **Today:** `cd web; npm run data:sync` (`web/scripts/sync-data.mjs`) copies
  `data/processed/web/graph.v1.json` to `web/public/data/graph.v1.json`, and the artist sets
  next to it as `graph.v1.sets.json` when the export wrote them; Vite serves them at
  `/data/graph.v1.json` (`VITE_GRAPH_URL`) and `/data/graph.v1.sets.json`.
- **Following the pointer (step 1.6):** `StaticFileSource`
  (`web/src/datasource/staticFileSource.ts`) fetches the configured URL; if the JSON is a
  pointer (`url`, no `nodes`; `parsePointer` in `contract.ts`) it resolves `url` against the
  pointer's own URL, fetches the graph, validates it with `parseGraphPayload`, and checks its
  `graphVersion` equals the pointer's. A plain graph file loads directly.
- **Locally:** `npm run data:sync` also copies `data/processed/publish/public/graph/` to
  `web/public/graph/` (gitignored); `npm run dev -- --mode published` then loads
  `/graph/v1/latest.json` (`web/src/config.ts`), exactly as production will.
- **Then:** `buildGraph` → Sigma.js renders; search, islands, filters and paths run on the
  loaded graph. Opening an artist fetches the sets file next to the graph once (only when the
  graph has `setsHash`; `web/src/datasource/setsSource.ts`) and lists their sets first in the
  details panel.
- **In production (Phase 2):** `npm run build -- --mode published` (or `VITE_GRAPH_URL` set at
  build time) → `web/dist/` → `aws s3 sync` to the site bucket; CloudFront serves the site at
  `/*` and the graph at `/graph/v1/*`. A plain `npm run build` would still load
  `/data/graph.v1.json`, which doesn't exist in production.
- **Checks:** the validator rejects unknown `schemaVersion` (clear `version` error) and any
  field-level problem (`schema` error); older files without `graphVersion` still load
  (tolerant reader).

## Stage 7: chat (Phase 4)
- A Python Lambda loads `graph/v1/latest.json` and the graph it names (by S3 key) through
  `src/graph_contract.py` (the same reader the publish gate uses), keeps it in memory between
  requests, and reloads when the pointer changes. So the chat sees exactly the rendered graph.
- Extra chat data (every set and its tracklist: dates, genres, track names) is a gold file built
  from the **same silver run** as the graph (`src/export_chat_sets.py`, row for row as the edge
  plays), so its names are the map's node ids. Private bucket:
  `gold/chat/sets.v1/latest.json` → `<version>.json.gz` (records `silverRunId`); the Lambda
  reads it like the graph pointer (`src/chat/sets.py`) and answers from the graph alone if it's
  missing. Uploaded by hand for now (section F); wiring it into the graph publish is a TODO.
- Requests carry `context.graphVersion` (what the user sees); every answer names the version it
  used in `meta.graphVersion`, so the front end can flag a mismatch.

---

## Which checks run when
| When | Check | Code | Stops what |
|---|---|---|---|
| Scrape | Bronze data quality: run completed, listing found sets, fetch and parse rates, keys and positions | `src/scrapers/quality.py` | A bad run being committed (and, on AWS, fails the execution → alert) |
| Before bronze → silver | Clean + silver checks + graph build, writing nothing | `src/check_bronze_clean.py` | Partial bronze replacing silver |
| Clean | Manifest last; unchanged data reused | `src/silver.py` | Half-written or duplicate runs |
| Clean | Silver data quality: row counts, nulls, formats, duplicates | `src/silver_quality.py` | Bad data reaching gold |
| Clean (bronze) | Sets table quality: unique `set_id`; `set_url`, `DJ`, `platform` present; row drop; YouTube coverage | `src/silver_sets.py` | A bad sets table reaching the map (stops the run) |
| Tests (`pytest`, `npm test`) | Golden file; unit tests | `tests/`, `web/src/**/*.test.ts` | Code drift between exporter and validator |
| Publish | Invariants; skip if unchanged; read-back hash; plays and sets files match the graph | `src/publish_graph.py` | A broken file going live; pointless republishes; another export's sets |
| Every page load | Full schema validation | `web/src/datasource/contract.ts` | Drawing a file it doesn't understand |
| First artist opened | Sets file schema; only 1001tracklists / YouTube links | `web/src/datasource/setsContract.ts` | Rendering an unexpected link |
