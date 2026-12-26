# Deepsets.io
This is the repository for [deepsets.io](https://map.deepsets.io).

Deepsets is an AI music search tool. Focussed on electronic dance music, it creates a network of connections between DJs based on the music that they play in livestreamed DJ sets. Communities that form around subgenres, music movements, labels, and so on are mined out of the graph. An AI chatbot (called The Selector) lets users search the graph and discover new artists, DJ sets and sounds.

## Contents
- [Tech Stack](#tech-stack)
- [Code Architecture](#code-architecture)
- [Data Source](#data-source)
- [V1.0 Acceptance Criteria](#v10-acceptance-criteria)
- [TODO List](#todo-list)
- [Running Locally](#running-locally)
- [Known Issues](#known-issues)
- [Skills](#skills) and [License](#license)

# Tech Stack
The guiding rule: do as much heavy lifting as possible offline, so the browser and the chat Lambda only read finished files.

| Layer | Technology |
|---|---|
| **Front end** ([web/](web/); plan in [docs/front_end_design.md](docs/front_end_design.md)) | Vite, React 19, TypeScript, Tailwind CSS. Graphology + Sigma.js draw a graph that the back end has already laid out (cosmos.gl is the alternative if the graph outgrows Sigma). Tests: Vitest, Playwright + axe |
| **Edge and hosting** | Cloudflare: a Worker serves the static site at map.deepsets.io, reads the published graph from R2, and proxies the chat to the Lambda |
| **Data pipeline** ([src/](src/)) | Python 3.12+, managed with [uv](https://docs.astral.sh/uv/). pandas + Parquet, rapidfuzz for fuzzy matching, NetworkX and igraph for graph analytics |
| **Cloud** (AWS) | S3 (bronze, silver and gold files), Lambda + Step Functions + EventBridge Scheduler (scraping), DynamoDB (chat limits and feedback), CloudWatch alarms and budgets |
| **Chat** ([src/chat/](src/chat/)) | FastAPI on Lambda, streaming server-sent events. Claude Haiku 5.5 through the Anthropic API. Retrieval runs inside the Lambda, in Python, over the graph held in memory (a semantic search step is planned; see [docs/data_enrichment.md](docs/data_enrichment.md)) |
| **Infrastructure and delivery** | Terraform ([infra/](infra/)) and GitHub Actions ([.github/workflows/](.github/workflows/)) with short-lived OIDC credentials |

# Code Architecture
Data moves through three layers (a "medallion" layout). Each layer is built only from the one before it, so any map in the browser can be traced back to the scrape that produced it.

| Layer | What it holds | Produced by |
|---|---|---|
| **Bronze** | Exactly what the sources said: gzipped pages (never overwritten) and parsed tables | `src/scrapers/` |
| **Silver** | One clean, deduplicated table of set lists, plus one row per set (`sets_table`), as versioned runs | `src/clean_br_data.py`, `src/silver.py`, `src/silver_sets.py` |
| **Gold** | Products built from silver: the web graph, the edge plays, the chat's set lists | `src/export_web_graph.py`, `src/export_chat_sets.py` |

```mermaid
flowchart LR
  subgraph offline["Offline: scheduled and run by hand"]
    SRC["Tracklist sites<br/>(1001tracklists etc.)"] --> SCR["Scraper<br/>EventBridge, Step Functions, Lambda"]
    SCR --> BRZ[("Bronze<br/>private S3")]
    BRZ --> CLN["Clean and fuzzy merge"]
    CLN --> SLV[("Silver<br/>Parquet runs")]
    SLV --> EXP["Export: edges, communities, layout"]
    SLV --> EXC["Export chat sets"]
  end
  EXP --> PUB["publish_graph"]
  PUB --> R2[("Public graph and plays<br/>Cloudflare R2")]
  EXC --> GLD[("Chat gold<br/>private S3")]
  R2 --> WRK["Cloudflare Worker<br/>map.deepsets.io"]
  WRK --> WEB["React + Sigma.js"]
  WEB -->|"/api/v1/chat"| WRK
  WRK --> LAM["Chat Lambda<br/>FastAPI + Claude Haiku"]
  R2 --> LAM
  GLD --> LAM
  LAM --> DDB[("DynamoDB<br/>limits, feedback")]
```

The step-by-step runbook (every command, every file written, which check runs when) is [docs/pipeline_map.md](docs/pipeline_map.md). The design is in [docs/backend_deisgn.md](docs/backend_deisgn.md), with the build steps in [docs/backend_build_plan.md](docs/backend_build_plan.md).

## Repository layout
| Path | What is there |
|---|---|
| [src/scrapers/](src/scrapers/) | The scraper: station list, polite HTTP client, per-site parsers ([sites/](src/scrapers/sites/)), bronze store, quality gate, track processor, CLI and the Lambda handlers |
| [src/set_dates/](src/set_dates/) | Dates undated sets (Brizm, ryser.id) by matching them to dated 1001tracklists sets |
| [src/clean_br_data.py](src/clean_br_data.py), [src/silver.py](src/silver.py), [src/silver_quality.py](src/silver_quality.py), [src/silver_sets.py](src/silver_sets.py), [src/check_bronze_clean.py](src/check_bronze_clean.py) | Cleaning, versioned silver runs, silver data-quality checks, the per-set table, and a check-only run on bronze |
| [src/network_analytics.py](src/network_analytics.py), [src/web_communities.py](src/web_communities.py), [src/web_layout.py](src/web_layout.py), [src/web_plays.py](src/web_plays.py), [src/web_sets.py](src/web_sets.py) | Typed edges, warm-started Leiden communities, the stable island layout, the songs behind each edge, and each artist's sets |
| [src/export_web_graph.py](src/export_web_graph.py), [src/graph_contract.py](src/graph_contract.py), [src/publish_graph.py](src/publish_graph.py), [src/refresh_web_graph.py](src/refresh_web_graph.py) | Export the web graph, validate it, publish it (or roll back), and one command that runs clean, export and publish |
| [src/chat/](src/chat/), [src/export_chat_sets.py](src/export_chat_sets.py), [src/chat_local.py](src/chat_local.py) | The chat back end, its set-list data, and a local server to develop it |
| [src/storage.py](src/storage.py), [src/build_scraper_lambda.py](src/build_scraper_lambda.py), [src/build_chat_lambda.py](src/build_chat_lambda.py) | Local-or-S3 storage with the same interface, and reproducible Lambda zips |
| [src/main.py](src/main.py), [src/genre_download_script.py](src/genre_download_script.py) | The original pipeline runner and the Spotify/Discogs genre script (legacy; see below) |
| [src/utils/data_loading.py](src/utils/data_loading.py), [src/resources/](src/resources/), [src/config.py](src/config.py) | All file paths (`PATHS`), the hand-maintained cleaning inputs, and `SEED` |
| [web/](web/) | The front end ([src/](web/src/)) and the Cloudflare Worker ([worker/](web/worker/)) |
| [infra/](infra/) | Terraform stacks: `bootstrap` (state bucket), `account` (budgets, alerts, GitHub roles), `pipeline` (private bucket, scraper), `edge` (Cloudflare zone and R2), `chat` (Lambda, DynamoDB, alarms) |
| [.github/workflows/](.github/workflows/) | `web` (checks and deploy), `publish-graph` (manual), `scrapers` and `chat` (checks and Terraform apply), `smoke` (live checks every 6 hours) |
| [tests/](tests/) | pytest suite for the Python code. Front end tests sit next to the code in `web/` |
| [docs/](docs/) | Design docs, the [graph schema](docs/graph_schema.md), the [data dictionary](docs/data_dictionary.md), and the published [contract samples](docs/contract/) |
| `data/` | `raw/` (read-only inputs, bronze) and `processed/` (everything derived). Not served on GitHub |

## Pipeline stages

### 1. Scrape tracklists into bronze
The scraper in [src/scrapers/](src/scrapers/) reads a station's listing from [1001 Tracklists](https://www.1001tracklists.com/) (one request), plans which sets to fetch or refetch, fetches each page politely (robots.txt, a delay between requests, a daily request budget, back-off on 429/5xx), and stores the pages and parsed tables as bronze. A run is only visible once its quality checks pass and its manifest is written last. Stations: Boiler Room, Mixmag Lab, HÖR, ADE, The Lot Radio and Kiosk Radio ([platforms.py](src/scrapers/platforms.py)); ryser.id and Brizm are supplementary and land in the same layout.

It runs on a laptop or on AWS, where a daily schedule (03:00 London) starts a Step Functions state machine that calls three Lambdas (plan, fetch, commit). The schedule has been on since 2026-12-14 and currently covers Boiler Room only until its backfill is done. Design: [docs/web_scraper_design.md](docs/web_scraper_design.md).

The [track processor](src/scrapers/track_parser.py) splits each raw track string into artists, featured artists, title, remixers, remix type and labels, with a confidence score.

### 2. Clean the data and fuzzy match (silver)
The [clean data script](src/clean_br_data.py) turns set lists into one clean table. Moving bronze into silver is deliberate, never automatic: check it first with `src.check_bronze_clean`, then write with `src.main --raw-source bronze --write-silver`. Until the backfill reaches the size of the original CSV, that check fails `row_count_drop` on purpose.
- **String cleaning:** repairs mojibake generically (UTF-8 read as cp1252, e.g. `FlÃ¼gel` → `Flügel`; a short hand list covers characters already lost to `?`), and turns unknown placeholders (`ID`, `?`, `Unknown Artist`, `Unreleased`, blanks) and generic version words (`Original`, `Extended`, `Vocal`, ...) into nulls.
- **Remixers** are read only from parentheticals that end in a remix keyword (`Remix`, `Edit`, `Flip`, `Rework`, `VIP`, `Dub`, ...), with word boundaries, so subtitles like `(Into Your Hands)` and `Dubplate` no longer create remixer nodes. **Featured artists** (`Artist ft. X - Title`, `(feat. X)`) are kept as metadata (`FeaturedArtists`, `Featured0..N`) and never become graph nodes.
- **Name splitting:** all artists, remixers and B2B DJs for a song are split out (on `&`, `and`, `x`, `b2b`, `vs.`, `ft.`, `;`, ` + `, ` / `), except names listed in [src/resources/no_split_names.txt](src/resources/no_split_names.txt). In the graph, the DJ, the artist(s) and the remixer(s) of each track are connected by typed edges.
- **Fuzzy merging** of all unique artists, in tiers. Names that differ only in case, accents or punctuation (`JAY-Z` / `Jay Z`) always merge. Every pair is also scored for string similarity: pairs above 92% between names of at least 8 characters are linked (the old 80% cutoff merged different artists, e.g. `Billy Turner` / `Molly Turner`), and pairs above 65% are saved to `FuzzyMatching.csv` for review. Linked names form clusters, and each cluster is replaced by its most frequent spelling. Manual corrections go in [src/resources/artist_merge_overrides.json](src/resources/artist_merge_overrides.json) (`never` / `always` merge a pair).
- **Quality checks** ([silver_quality.py](src/silver_quality.py)) run before anything is written: critical failures (missing columns, a row count that fell by more than 50%, nulls in key columns) write no run; warnings are recorded in the run's manifest.
- **Output:** `data/processed/silver/cleaned_boiler_room_data/run=<runId>/data.parquet`, then `_manifest.json` last. Identical data reuses the latest run.

Fuzzy matching is not very precise (hence the name): a low threshold merges completely different artists, a high one misses artists that should merge. Over-merging is the greater risk here, because it adds "bridge" connections between communities or places artists in the wrong community, which makes community detection less accurate. The histograms below show the string similarity of all artist pairs; the red line is the merge threshold.

[![Histogram of string similarity results for all combinations of artists](Images/histogram_of_similarity_values.png)](Images/histogram_of_similarity_values.png)
[![The tail of the histogram for detailed analysis](Images/tail_of_histogram.png)](Images/tail_of_histogram.png)

### 3. Genre data from Spotify and Discogs (paused)
[src/genre_download_script.py](src/genre_download_script.py) searches each unique (artist, track) pair once with [Spotipy](https://github.com/spotipy-dev/spotipy) and the [Discogs client](https://github.com/joalla/discogs_client), caching results to `data/processed/` so an interrupted run resumes. It has unit tests with mocked clients but has not been run against the live APIs since the fixes below, and its calls are switched off in [src/main.py](src/main.py). The plan that replaces it is [docs/data_enrichment.md](docs/data_enrichment.md): grounded artist and island profiles built from our own data, then embedded for vector search.

### 4. Graph analytics, export and publish (gold)
- **Edges:** the graph has one node per artist name and four typed, weighted edge types: `played` (DJ → artist/remixer), `remixed` (remixer → artist), `collab` and `b2b` ([docs/graph_schema.md](docs/graph_schema.md)).
- **Communities and layout:** [web_communities.py](src/web_communities.py) runs Leiden, warm-started from the previous membership so the map stays stable between refreshes (`--fresh-communities` recomputes from scratch; `--relayout` also moves the islands). [web_layout.py](src/web_layout.py) places each community as an island that keeps its position.
- **Export:** `uv run python -m src.export_web_graph` writes `graph.v1.json` (versioned `graphVersion = <time>-<sha8>`), a manifest and the layout state. The browser does no graph computation.
- **Publish:** `src.publish_graph` validates the file ([graph_contract.py](src/graph_contract.py)), uploads the immutable versioned file, reads it back, and only then moves the `latest.json` pointer. Unchanged data is skipped, `rollback` repoints to an older version, and the newest 10 versions are kept.
- **Edge plays:** the songs behind each link are exported as up to 256 small shard files ([web_plays.py](src/web_plays.py)) that the Worker reads on demand.
- **Artist sets:** each artist's sets (as DJ, and where their tracks were played) go in one small file next to the graph ([web_sets.py](src/web_sets.py)), with titles and YouTube links from the silver `sets_table` ([silver_sets.py](src/silver_sets.py)).
- **Chat data:** [export_chat_sets.py](src/export_chat_sets.py) writes every set and its tracklist, from the same silver run as the graph, so its names are the map's node ids.
- **Legacy visualisation:** `src.main` still runs a weighted, seeded Louvain detection and plots it with Graphistry. In my experience Graphistry visualises large graphs better than most Python packages, although its aesthetic can be underwhelming. This is not on the web path.

### 5. Front end and edge
[web/](web/) downloads `latest.json`, follows it to the graph file, validates it (`parseGraphPayload`), and draws it with Sigma.js: search, islands, filters by edge type, shortest paths between artists, the songs behind a link, and each artist's sets with YouTube and tracklist links. The Cloudflare Worker ([web/worker/](web/worker/)) serves the site with strict security headers, reads graph and play files from R2, and passes `/api/*` to the chat Lambda. The graph file format is a contract shared by the exporter and the browser ([docs/front_end_design.md](docs/front_end_design.md)); changing it means changing both together.

### 6. Chat: The Selector
A question goes browser → Worker (adds a shared secret, so direct calls to the Lambda get a 403) → FastAPI app → harness, which guarantees exactly one answer or one error per turn and streams events (`meta`, `status`, `delta`, `suggestions`, `done`, ...). The core ([src/chat/core.py](src/chat/core.py)) runs three Haiku agents ([agents.py](src/chat/agents.py)):
1. **Triage** classifies the question and plans which lookups to run;
2. the lookups run in Python over the graph and set lists in the Lambda's memory ([agent_tools.py](src/chat/agent_tools.py));
3. **Assess** decides whether that is enough (at most 3 more steps)
4. Then **Answer** writes the reply.

Per-visitor rate limits, a daily spend cap and an off-topic lockout are kept in DynamoDB ([limits.py](src/chat/limits.py)). Run it locally with `uv run python -m src.chat_local serve`. More: [src/chat/chat_readme.md](src/chat/chat_readme.md) and [docs/graphRAG_llm_engineering.md](docs/graphRAG_llm_engineering.md).

### 7. Infrastructure and delivery
Terraform stacks are applied by hand or by CI. Merging to `main` deploys the site (`web`), the scraper (`scrapers`) and the chat (`chat`); the graph is published from a manually started `publish-graph` run. CI roles are deliberately narrow: they can update what they own but not widen their own permissions. Credentials, rotation, limits, rollbacks and "why is the chat broken" are in [docs/pipeline_map.md](docs/pipeline_map.md).

# Data Source
Tracklist data comes from [1001 Tracklists](https://www.1001tracklists.com/), which holds fan-maintained tracklists for shows and DJ sets; for Boiler Room sets it goes back to 2010. Its pages also link out to track information from services such as Beatport. Because it is community maintained, data quality is *very patchy*: genres are often missing, artist spellings change, and so on. That is why cleaning and fuzzy matching matter so much here.

Genre data (paused, stage 3) comes from Spotify and Discogs. Three caveats:
- Spotify provides genres for **artists** rather than individual songs. That made searching easier but limits the precision of any NLP analysis. As communities are clusters of artists, this is acceptable.
- Discogs often tags dance music songs with only "Electronic".
- Given the tracklist quality, matching tracks, artists and especially remixes or edits on the two platforms is hard, which limits quality further.

# V1.0 Acceptance Criteria
- [x] Web scraper module, running on AWS (Lambda and Step Functions, daily)
- [x] Modern front end
- [x] Live website (map.deepsets.io)
- [x] Basic LLM chat feature live
  - [ ] Stretch goal: full GraphRAG capability (vector search and artist profiles; see TODO 4)

# TODO List
Numbers are kept stable because docs refer to them (e.g. TODO 6, 10 and 11). Items struck through are done; new items continue from 20.

1. ~~Create AWS infrastructure to improve the crawler and access to data~~ Done: scrapers run daily on AWS ([docs/web_scraper_design.md](docs/web_scraper_design.md)); Mixmag, HÖR, ADE, The Lot Radio and Kiosk Radio are supported (`--platform all`).
   - Finish the Boiler Room backfill, then enable the other stations (`scraper_platforms` in `infra/pipeline`).
   - Add Keep Hush, SECTION, Radio Rudina etc.
2. ~~Change front end to sleek, website-ready visualisation~~ Done: 1.0 of the front end is live.
3. ~~Greatly improve ability to graph / resources required~~ Done: the graph is not rendered in the browser but published by the back end.
4. **Develop the GraphRAG solution.** In progress: the chat is live with triage, exact-name artist lookup, assess and answer. Next: vector search and artist/island profiles ([docs/data_enrichment.md](docs/data_enrichment.md)); community labelling from text, unsupervised.
5. ~~Change edges to contain meaning (artist played this person's song)~~ Done: edges are typed (`played`, `remixed`, `collab`, `b2b`) and weighted; see [docs/graph_schema.md](docs/graph_schema.md).
6. Improve data principles: artists should have IDs (sets now have `set_id`s; an artist's `id` is still its name, and changing that is a graph contract change).
7. Consider using a local LLM or Claude LLM calls to merge artists (and for the LLM adjustment in the acceptance criteria). Deferred for now.
8. Finish the genre search: needs a live run, and genres still need to reach the graph (Known Issue 14). Paused; see stage 3.
9. ~~Capture featured artists (`feat.` / `ft.`) as track metadata~~ Done (2026-12-06): `FeaturedArtists` / `Featured0..N`; they are not graph nodes (Known Issue 16).
10. **Add a date filter to the front end** (show only sets within a date range). Needs back-end support: aggregated edges carry no dates, so the back end must either recompute weighted edges (and ideally layout/communities) for a requested range, or export per-period edge weights the front end can sum. See [docs/front_end_design.md](docs/front_end_design.md), stage 4.
11. ~~Recompute the web graph's communities from scratch every few months~~ Done: `uv run python -m src.export_web_graph --fresh-communities`. Normal refreshes warm-start Leiden so the map stays stable, but communities slowly drift from what a fresh detection would find.
    - 11.a: Set up infra to run the recompute and republish after the scrapers.
12. **Rebuild the front end for scale before the dataset grows** (front-end stage 5; do this when the new scrapers land, not before). The front end currently downloads and draws the whole graph at once, which is fine at ~10k artists but not at the ~100k expected with more sources. Needed: tiered loading (an overview first, each community's detail on zoom), a compact contract v2 (columnar/binary), a frame-rate check at 10x synthetic scale, and possibly cosmos.gl. See [docs/front_end_design.md](docs/front_end_design.md), stage 5.
13. ~~**Data corruption in cleaning and the graph**~~ Done: Scraper now handles mojibake, see above. 
14. ~~**Export and publishing**~~ ([src/graph_contract.py](src/graph_contract.py), [src/publish_graph.py](src/publish_graph.py))
    - Validate the layout state properly: only valid JSON is checked, so `[]` is accepted.
    - `rollback` should check the file's internal `graphVersion` matches the one requested.
    - Before reporting "unchanged", check that the live graph file exists.
    - Harden the validator: reject `NaN` coordinates, unknown edge types and negative weights, and flag non-object edges instead of skipping them.
    - ◦ Rounding drift changing `graphVersion` on unchanged data; atomic writes of the graph, layout state and manifest in `data/processed/web/`; catching bad keys, non-UTF-8 state and AWS errors.
    - Moot now: retrying a failed CDN invalidation (public files are on Cloudflare R2, which needs none).
17. **Pipeline behaviour**
    - `plt.show()` is called unconditionally in `clean_data`; only `check_bronze_clean` forces a non-interactive backend, so `refresh_web_graph` can block on a window.
    - Move `logging.basicConfig` out of `main.py` and `genre_download_script.py` (it runs at import).
18. **Minor fixes**
    - `git_revision` runs in the current directory, not the project root.
    - Add an override for a legitimate large drop in rows, which currently blocks every silver write.
    - ◦ The silver content hash distinguishing `1` from `"1"`; an entirely empty `Artist` or `DJ` column crashing cleaning; catching connection errors and saving the cache in the Spotify flow.
19. **Follow up on what the review did not cover**
    - Measure how much the items above affect the real data and cached pages.
    - Check Discogs matching against the live API: it compares a track name with a *release* title and relies on `artists_sort` (TODO 8, Known Issue 17).
    - Review `infra/` in full, and how the front end renders scraped names.
20. **Retire the legacy path.** Silver still reads the original CSV (`data/raw/1001_tracklist_set_lists.csv`) until the bronze backfill is as large; after that, remove or isolate `src/main.py`'s Graphistry/Louvain plot, the genre script and `src/data_crawlers/`.
21. **Wire `export_chat_sets` into the graph publish.** After publishing from a new silver run, the chat's set-list file is uploaded by hand ([docs/pipeline_map.md](docs/pipeline_map.md), section F).
22. Add a screenshot of the live map to this README.

Parked ideas: re-implement the Graphistry visualisation with Neo4j; label communities by genre text (NLP) once genre data reaches the graph.

# Running Locally
Clone the repository and install the Python environment ([uv](https://docs.astral.sh/uv/)); the front end needs Node 24 (`web/.nvmrc`).
```
uv sync
uv run pytest                                              # Python tests
uv run python -m src.refresh_web_graph                     # clean → silver → export → publish to a local fake bucket (nothing goes live)
cd web; npm ci; npm run data:sync; npm run dev -- --mode published   # the map on http://localhost:5173
uv run python -m src.chat_local serve                      # the chat API on http://localhost:8000
```
Other entry points: `uv run python -m src.scrapers.cli run --platform BoilerRoom --dry-run` (what a scrape would fetch), `uv run python -m src.check_bronze_clean` (check bronze before it becomes silver), and `npm run typecheck`, `npm run lint`, `npm test`, `npm run e2e` and `npm run build` in `web/`. Lint changed Python files with `uv run ruff check --fix <files> && uv run ruff format <files>`. Publishing, deploying and rolling back are in [docs/pipeline_map.md](docs/pipeline_map.md).

Secrets live in a gitignored `.env`:
- `ANTHROPIC_API_KEY` for the chat.
- `TRACKLISTS_COOKIE` (optional) for scraping while logged in to 1001 Tracklists. Never commit it.
- `YOUTUBE_API_KEY` (optional) for `src.set_dates`.
- Graphistry, Spotify and Discogs credentials, only for the legacy `uv run python -m src.main` run (which also needs a Graphistry account for its plot).

# Known Issues
See [docs/graph_schema.md](docs/graph_schema.md) for how these affect the graph. Numbers are kept stable because tests and docs refer to them.

**Open**

- **14. Spotify/Discogs genre data never reaches the graph** (deferred): the aggregated edges carry no track details, and the genre columns are not used downstream (the genre flow is off in `main.py`). Only the scraped 1001 `Genre` is carried, on the per-play edge list.
- **17. Genre script not verified against the live APIs:** the fixes are covered by unit tests with mocked Spotify/Discogs clients only. In particular, Discogs matching reads `artists_sort` on each search result, which may trigger an extra request per result and be slow under the ~60 requests/minute limit.
- **18. Inter-community edges are not visually distinguished** in the legacy Graphistry plot: `IsInterCommunity` is computed, but the encoding still colours edges by the source node's community.
- **19. Stale docs:** the figures in [docs/data_dictionary.md](docs/data_dictionary.md) predate the cleaning fixes; re-run cleaning and refresh them. [docs/graph_schema.md](docs/graph_schema.md), [docs/front_end_design.md](docs/front_end_design.md) and the data dictionary also still describe Known Issue 16 as open.

**Fixed**

| # | Issue | Fixed |
|---|---|---|
| 1 | Empty-string hub node: whole-cell `?`, `ID`/`Id`/`id` and blanks now become NaN, so they never form a node | 2026-11-20 |
| 2 | Missing comma in the mojibake fix list turned every `Ã` into `‚`; the list is now a tested constant (and mojibake is repaired generically) | 2026-11-20 |
| 3 | B2B split regex: the escaped pipe meant `" and "` never split. Names now split on `&`, `and`, `x`, `b2b` (case-insensitive), with a do-not-split list | 2026-11-20 |
| 4 | Fuzzy merging was single-pass and non-transitive: now clusters linked names and uses the most frequent spelling, with `never`/`always` overrides | 2026-11-20 |
| 5 | `clean_data` relied on a global `raw_df` and mutated its input: it now works on a copy | 2026-11-20 |
| 6 | Edge community was arbitrary for inter-community edges: edges now carry `CommunitySource`, `CommunityTarget` and `IsInterCommunity` | 2026-11-20 |
| 7 | Louvain was unseeded: now uses `SEED` from [src/config.py](src/config.py) | 2026-11-20 |
| 8 | Graph was undirected and unweighted: edges are now typed, directed where meaningful, and weighted by play count | 2026-11-20 |
| 9 | `create_edglist` return annotation | 2026-11-20 |
| 10 | Genre match thresholds were effectively disabled: now a single `MATCH_THRESHOLD = 60` on the 0–100 scale | 2026-11-20 |
| 11 | `ArtistIDs` could be `None`: handled; genres are fetched in batches and cached per artist | 2026-11-20 |
| 12 | A non-400 `SpotifyException` left `test_search` unbound: now logged and returns `None` | 2026-11-20 |
| 13 | `DiscogsTrackID` was misnamed: renamed `DiscogsGenres` | 2026-11-20 |
| 15 | Generic remix words (`Original`, `Extended`, `Radio`, `Club`) became remixer nodes: now NaN (`GENERIC_REMIX_PATTERN`) | 2026-11-20 |
| 16 | Featured artists were recorded as remixers: remixers now need a remix keyword, and `ft.`/`feat.` names go to `FeaturedArtists` / `Featured0..N` (never nodes) | 2026-12-06 |

# Skills
- AWS and cloud architecture, security, IAM
- Terraform, IaC

# License
Copyright (C) 2024-2026 byrnesy924

The code in this repository is licensed under the [GNU Affero General Public License v3.0 only](LICENSE) (AGPL-3.0-only), without any warranty. If you run a modified version as a network service, the license requires you to offer its users the corresponding source. Versions previously published under the MIT License remain available under those terms.

**Data is not covered.** Tracklist data originates from [1001 Tracklists](https://www.1001tracklists.com/), and genre data from Spotify and Discogs. This license grants no rights over that third-party data, including data derived from it.
