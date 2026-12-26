# Web scraper design and implementation plan

Living document. It covers the scrapers that feed the pipeline: what they do today, the target
design on AWS Lambda and Step Functions, the contract between the scrapers and the clean job
(the bronze contract), and the implementation plan. Update the **Status** column and the
[Decision log](#decision-log) as stages land.

Related documents:
- `docs/backend_deisgn.md`: the downstream pipeline (silver `runId`, graph export, publishing).
  This document fills in its first box, `scrapers ──► raw (bronze)`.
- `docs/front_end_design.md`: the graph contract the whole pipeline ends in.

## Goals
- Scrape set tracklists from more than one radio station or platform (Boiler Room first, then
  others such as Rinse FM and NTS), and from more than one website.
- Run unattended on AWS: Lambda functions orchestrated by Step Functions, on a schedule.
- Add a new station by adding a config entry, not by writing a new script.
- Never lose what has already been scraped, and never scrape the same page twice without a reason.
- Be polite to the sites: low request rates, clear errors, and no scraping the sites forbid.
- Expand to Mixmag, Hoer, The Lot Radio, Kiosk Radio, Keep Hush, SECTION, ADE, Radio Rudina, and
  other techno focussed platforms. On 1001tracklists since 2026-12-08: Boiler Room, Mixmag (Lab),
  HÖR, ADE, The Lot Radio and Kiosk Radio.
---

## Where we are today

| | `src/data_crawlers/scrape_live_1001tracklist_data.py` | `src/data_crawlers/scrape_live_tracklist_data.py` |
|---|---|---|
| Site | 1001tracklists.com | livetracklist.com |
| Finds sets from | The Boiler Room "source" index page; keeps links whose text contains `@` | 13 hardcoded sitemap XML pages; keeps URLs matching `boiler\|room` |
| Fetches | Local HTML cache first (`PATHS.scraper_cache`); otherwise spoofed browser headers, a hardcoded session cookie, `sleep(1)`, one retry on 429 | Plain `requests.get`, no cache, no status check, `Pool(4)` |
| Parses | schema.org microdata (`itemprop="tracks"`: `name`, `byArtist`, `genre`) | CSS classes (`track-row`, `artist`, `title`); DJ from `<h1>` |
| Columns | TrackName, Artist, Genre, Number (int), DJ, Date (ISO, from the URL) | Number (str), Artist, TrackName, DJ, Date (`"Mon DD, YYYY"`) |
| Output | `tracklist_1001_set_lists.csv`, the default input of `src/main.py` | `live_tracklist_set_lists.csv`, which nothing reads |

Only the 1001tracklists scraper feeds the pipeline today. The livetracklist scraper is an
earlier attempt whose output is unused. **Decision (2026-11-26): livetracklist is kept** and
ported as the second site adapter in stage 5. It adds coverage and is the first test that the
adapter interface works for a site other than 1001tracklists. **Reversed 2026-12-14: dropped**
(stage 5, "livetracklist dropped"); both legacy scripts are deleted.

### Problems to fix
**1001tracklists scraper**
- `status_code = -1` (line 122) forces the fallback, so discovery always reads a hand-saved
  index page. Discovery has never been automated.
- Failures are silent:
  - a non-200 response parses `""` into an empty DataFrame;
  - a successful retry after a 429 isn't cached;
  - no date in the URL raises `IndexError`;
  - the `FileNotFoundError` path leaves `self.response` unset, so `get_set_information` raises
    `AttributeError`.
- The cache key is the set name with some characters stripped, so two sets with the same name
  overwrite each other's cache. The set URL and the site's set id are not kept.
- `logging.basicConfig(filename=...)` runs at import time and writes to the current directory,
  which is read-only on Lambda.
- "Boiler Room" is assumed in the index URL and in the "DJ @ Boiler Room" link-text format.

**livetracklist scraper**
- The `room` pattern matches any URL containing "room".
- `multiprocessing.Pool` fails on Lambda (no `/dev/shm`).

**Both**
- No source site, channel, set URL, scrape time or parser version in the output, so rows can't
  be traced or deduplicated across sources.
- Fetching and parsing happen in one step, so a parser fix means scraping everything again.

### Site terms
1001tracklists actively blocks automated access despite their terms and conditions not preventing scraping or data usage, and Lambda requests come from AWS data-centre
IP addresses, which sites block more readily. Before scaling up, check each site's terms and
`robots.txt`, and ask for access where it is needed. The design is slow and polite by default.
Rotating proxies or browser fingerprints to get around blocks is out of scope.

---

## Target design

### Fetch, then parse: three functions per site
Each website gets one adapter:

```
discover(platform)   -> list[IndexEntry]  # which sets exist on this platform, with listing stats
plan(entries, stored) -> list[FetchTask]  # new / recheck / skip (recheck rules, below)
fetch(task)          -> raw HTML          # stored unchanged in bronze; never overwritten
parse(html, set_ref) -> ParsedSet         # pure function: no network, no clock, no file system
```

- **`IndexEntry`:** `site`, `platform`, `site_set_id`, `set_url`, `set_title`, plus what the
  listing shows: `set_date`, `ided_count`, `track_count`, media flags. `site_set_id` is the
  site's own id for the set (for 1001tracklists, the id in the tracklist URL, e.g. `1qp11qkk`),
  never a name.
- **`ParsedSet`:** one `sets` row, its `set_links` and `tracklists` rows (the bronze contract,
  below), plus a list of parse warnings.
- **Why split them:** `parse` can be unit-tested on saved HTML, and it can be re-run over every
  stored page when a parser changes, with no requests to the site.
- **Platforms are config, not code.** 1001tracklists has a "source" page per station or platform,
  so one adapter and one parser cover all of them. `platform` is the station or streaming
  platform the set was played on (`BoilerRoom`, `Mixmag`, `HOR`, `ADE`, `TheLotRadio`,
  `KioskRadio`, later `RinseFM`, `NTS`, …); `site` is the website it was scraped from.
- **Platform names are shared across sites** (ryser.id also uses `HOR`, `Mixmag`, `ADE`), so
  stage 6 can match on `(DJ, set_date, platform)`. `Mixmag` is 1001tracklists' "Mixmag Lab"
  source.
- **A set listed by two sources** (e.g. a Boiler Room x ADE set) is stored under both platform
  partitions with the same `set_id`. `load_bronze_sources(tracklists_sources())`
  (`src/utils/data_loading.py`) keeps one copy and lists every platform in `platforms`.

```python
# src/scrapers/platforms.py
PLATFORMS = [  # _source(platform, source_id, slug) -> /source/<source_id>/<slug>/index.html
    _source("BoilerRoom", "gpcruv", "boiler-room"),
    _source("Mixmag", "tg6k3v", "mixmag-lab"),
    _source("HOR", "kjjlqm", "hor-berlin"),
    _source("ADE", "f4lzj3", "amsterdam-dance-event"),
    _source("TheLotRadio", "5lhngv", "the-lot-radio"),
    _source("KioskRadio", "3vrm13", "kiosk-radio"),
]
```

- Run one, several or all: `run --platform Mixmag KioskRadio`, `run --platform all`. Platforms
  run in turn through one client, so the crawl delay holds across them. Each is its own bronze
  run with its own recheck plan, cap and quality checks.

- Take the DJ, date and platform from the page's own metadata, not from the "DJ @ Boiler Room"
  link text, which only works for Boiler Room.

### 1001tracklists: what the site looks like (checked 2026-12-06)
- **robots.txt:** `/tracklist/`, `/source/`, `/track/` and `/ajax/` are allowed for `*`;
  `Crawl-delay: 8`. An honest User-Agent with no cookie gets HTTP 200.
- **Index (discovery):** the source page serves the first 15 sets as `div.bItm.oItm[data-id]`,
  each with the set link, `title="tracklist date"`, `title="IDed tracks / total tracks"`
  (`23/24`, or `all/24`) and media icons; the set link is also in the row's
  `onclick="window.open('/tracklist/<id>/<slug>.html')"` (used when the title link is missing).
  More sets load on scroll by `POST /ajax/get_data.php`; the response is
  `{"success": true, "data": "<same bItm HTML>"}` (plus `bItmH` year headers).
- **Discovery is one request (decided 2026-12-08):**
  `width=1920&type=source&idScrollObject=gpcruv&subtype=tracklists&count=10000000&pos=0&order=date`
  returns the whole listing, newest first (1,492 sets on 2026-12-08, a few MB). `count` is
  `--listing-count` (default: everything); `id` isn't needed with `pos=0`.
  - It replaced a page-by-page walk (`count=10`, as the page scrolls), which ran into the
    site's limit for anonymous visitors after a few hundred sets: `{"success": false,
    "message": "You have reached our access limit. Please create an user account to access
    more data."}`. If that answer ever comes back, discovery records `access_limit` and the
    run stops before any page (set pages share the limit: see "The site's access limit" in
    stage 4). We don't log in or retry against the limit (open decision 5).
  - **Backlog:** every set any committed run discovered but bronze has no parse for is planned
    as `new` in later runs (newest set first), so the fetch cap never loses a set.
  - **Saved index:** `cli.py seed-index` records the sets on a saved listing page
    (`1001Tracklist-BR-Index.html`: 1,331 sets, 2010-08-17 to 2024-10-27) into the backlog,
    without requests. Done 2026-12-06; the one-request listing now covers it too.
- **Set page:** `h1#pageTitle` with one `/artist/<slug>/tracklists.html` link per DJ; schema.org
  `MusicPlaylist` meta (`datePublished` = set date, `numTracks`, `genre`, `author`); page
  `datePublished` / `dateModified` (posted / last edited); a "General Information" block with
  `IDed 23 / 24`, duration and the short link; media: YouTube `embedUrl`, SoundCloud iframe
  (`api.soundcloud.com/tracks/<id>`).
- **Track row:** `div.tlpItem` with `data-id` (row id), `data-trackid` (the site's track id) and
  `data-isided="true"` when identified; `_tracknumber_value` (number), `_cue_seconds` (cue);
  `span.trackValue` (visible "Artists - Title (Remix)" with `/artist/`, `/track/` links);
  `span.trackLabel` (label, `/label/<id>/` link); meta `name`, `byArtist`, `duration`, `genre`,
  `url`; "rework of track" / remix links to the original track; an unidentified title is
  `span.redTxt` "ID".
- The label is not part of the visible track text. The site's "copy track name" format is
  `Artist - Title (Remix) [LABEL]`; bronze stores the parts and that composed string.

### Code layout (new code in `src/scrapers/`)
| File | Contents |
|---|---|
| `src/scrapers/models.py` | `Platform`, `IndexEntry`, `ParsedSet`, `SetRow`, `SetLinkRow`, `TrackRow` (dataclasses) and `BRONZE_SCHEMA_VERSION` |
| `src/scrapers/platforms.py` | The platform config list |
| `src/scrapers/sites/onethousandone.py` | 1001tracklists adapter: `discover` (index + AJAX pages), `parse_index`, `parse` |
| `src/scrapers/recheck.py` | The `plan` step: which sets to fetch, re-fetch or skip (pure function) |
| `src/scrapers/track_parser.py` | Step 2: splits the raw track string into artists, title, remixers, remix type, label |
| `src/scrapers/http.py` | One polite HTTP client: honest User-Agent, timeout, typed errors for 403/404/429/5xx. No sleeps; Step Functions does retries and waits |
| `src/scrapers/bronze_store.py` | Reads and writes the bronze layout (below) on a local folder or `s3://`, through one interface |
| `src/scrapers/quality.py` | Bronze data-quality checks (below) |
| `src/scrapers/handlers.py` | Thin Lambda entry points: `discover_handler`, `fetch_handler`, `parse_handler` |
| `src/scrapers/cli.py` | Runs the same steps locally: `uv run python -m src.scrapers.cli --platform BoilerRoom [--mode incremental\|full\|reparse] [--max-fetches N] [--dry-run]` |
| `tests/test_scrapers_*.py`, `tests/fixtures/scrapers/` | Parser tests on two or three saved pages, store tests on a temp folder, handler tests with `moto` |

The legacy scripts in `src/data_crawlers/` were deleted on 2026-12-14 (1001tracklists: replaced
by `src/scrapers/`; livetracklist: dropped, stage 5).

### Step Functions flow

```
EventBridge schedule (weekly)
  └─► Step Functions: ScrapePlatform (one execution per platform, or a Map over PLATFORMS)
        1. Discover λ      index page(s) → set_index for this run → S3
                           diff against the bronze current view → recheck plan → to_fetch list → S3
        2. Distributed Map over to_fetch (ItemReader from S3), MaxConcurrency 1–2 per site
             └─► Fetch λ   one page → bronze/html/…   (skips if already stored)
                 Wait 8–12 s (robots Crawl-delay: 8)
                 Retry on 429/5xx: backoff 30 s × 2, max 4 attempts; 403/404 recorded, not retried
        3. Parse λ         every page fetched in this run → sets + set_links + tracklists parquet
        4. Quality λ       bronze checks; a critical failure stops here
        5. Commit          write _manifest.json (the commit marker) → EventBridge event
                           → triggers the clean job (silver runId, backend_deisgn.md)
```

- **Step Functions:** an AWS service that runs a state machine (a JSON-defined workflow) and
  handles retries, waits and fan-out, so the Lambdas stay small.
- **Distributed Map:** a Map state that reads its item list from S3 instead of the state
  payload. The state payload is limited to 256 KB, too small for thousands of set refs.
- **Rate limiting lives in the state machine** (`MaxConcurrency`, `Wait`, `Retry`), not in
  `sleep` calls inside a Lambda, which you pay for.
- **Parse is batched.** One Parse Lambda per run writes one parquet file per table, instead of
  thousands of tiny files.
- **Incremental by default:** only new `set_id`s are fetched, plus the re-fetches the recheck
  rules (below) ask for.
- **Re-parse mode:** a separate execution input `{mode: "reparse"}` skips steps 1–2 and parses
  every stored page with the current parser, writing a full run.
- **Lambda rules:** log to stdout (CloudWatch), write only to `/tmp` or S3, no `multiprocessing`,
  no secrets in code (none are needed today; if one is, it goes in Secrets Manager).

### Recheck rules (the `plan` step)
Tracklists are filled in by users over time, mostly as unreleased tracks get released. The
scraper keeps no extra state: each run derives the action for every set from the current bronze
view (newest parse, its ID counts, how many re-fetches left `tracklist_hash` unchanged) and the
listing. A set "has open IDs" when any track is `full_id` or `partial_id`.

| Set state | Action |
|---|---|
| Not in bronze | `fetch` |
| Listing's IDed/total differs from the stored parse | `refetch` now (someone edited it) |
| Set date < 30 days ago | `refetch` if last fetched ≥ 7 days ago |
| Open IDs, set < 1 year old | `refetch` if last fetched ≥ 30 days ago |
| Open IDs, set 1–3 years old | `refetch` if last fetched ≥ 180 days ago |
| Open IDs, set > 3 years old, or the last 3 re-fetches changed nothing | `skip` (frozen) |
| Fully identified | `skip`; a reparse still applies parser fixes |

- `--force <set_id>` overrides the rules. Every run lists the whole platform in one request, so
  "listing changed" is checked for every set each run.
- Per-run cap (`--max-fetches`, default 150), in priority order: forced, new, listing changed,
  cache lossy, recent, oldest last fetch. Sets over the cap are `skip` / `over_cap` and come up
  again next run.
- A set has "open IDs" by the visible text (`id_status`), not the site's `data-isided` flag:
  some fully named tracks lack the flag.
- "Changed nothing" compares `tracklist_hash` (SHA-256 of the parsed track rows), not the HTML,
  which differs on every load (ads, view counts).

### HTTP behaviour
- Only request `allowed_hosts` (required by `PoliteClient`, set per site): a URL on any other
  host is `disallowed` without a request (not even its `robots.txt`), and a redirect to one is not
  followed (checked on each hop, before it is requested). A scraped link can't send the client
  elsewhere, and the account cookie only ever goes to its own host.
- Check `robots.txt` once per run; never request a disallowed path. Rules are matched as RFC
  9309 says (longest match wins), by our own `Robots` in `http.py`: `urllib.robotparser` used the
  first matching rule before its 2025 patch releases, so the answer depended on the Python version.
- Honest User-Agent naming the project; no cookies, no browser imitation.
- Locally: 8–12 s between requests (robots `Crawl-delay: 8` plus jitter). On AWS the state
  machine's `Wait` does this.
- 429 or 5xx: back off 30 s, 60 s, 120 s, then record and move on. 404: recorded as
  `not_found`. 5 `403`s in a row abort the run (`blocked`): the site is refusing us.

### Rough cost (per weekly run, ~3,000 sets on first load, ~50 new sets afterwards)
| Resource | Cost driver | Estimate |
|---|---|---|
| Step Functions (Standard) | State transitions, $0.025 per 1,000 | First load ≈ 15k transitions ≈ $0.40; weekly runs cents |
| Lambda | GB-seconds; mostly waiting on the network | Well within the free tier |
| S3 | Storage + requests | 3,000 gzipped pages ≈ 0.2 GB ≈ cents per month |
| CloudWatch Logs | Log volume | Set retention to 30 days |

---

## The bronze contract (scrapers ↔ storage ↔ clean job)
The bronze layer is the boundary between the scrapers (producers) and the clean job
(consumer). This section plays the same role for the data pipeline that the front end ↔ back
end contract plays for the site: either side can change its code freely as long as this holds.
A change to it is a contract change: bump `bronzeSchemaVersion`, update this section, the
writer (`src/scrapers/bronze_store.py`) and the reader (`src/utils/data_loading.py`) together.

### 1. Who owns what
| Scrapers (producers) | Clean job (consumer, `src/main.py` → silver) |
|---|---|
| Discovering sets per platform | Reading the current bronze view (part 5) |
| Fetching and storing raw HTML, unchanged | Typing, cleaning, artist merging (`clean_br_data`) |
| Parsing HTML into bronze rows (as-scraped text, plus the few parsed fields used in keys) | Deduplicating the same set across sites |
| Bronze data-quality checks; never committing a run that fails them | Silver data-quality checks; writing the silver `runId` and manifest |
| The run manifest (the commit marker) | Recording which bronze runs it read in the silver manifest |

The scrapers never clean names or merge artists. The clean job never makes requests to a site.

### 2. Storage layout
Everything is in the private bucket (`backend_deisgn.md`, Storage), with S3 versioning on.
Locally, the same layout sits under `data/raw/bronze/` with the same keys (decided 2026-12-06).

```
bronze/html/site=<site>/set_id=<site_set_id>/fetched=<fetchedAt>.html.gz       immutable raw page
bronze/runs/site=<site>/platform=<platform>/run=<runId>/set_index.parquet       what discovery found + planned action
bronze/runs/site=<site>/platform=<platform>/run=<runId>/fetch_log.parquet       one row per fetch attempt
bronze/runs/site=<site>/platform=<platform>/run=<runId>/sets.parquet            one row per parsed set
bronze/runs/site=<site>/platform=<platform>/run=<runId>/set_links.parquet       media links per set
bronze/runs/site=<site>/platform=<platform>/run=<runId>/tracklists.parquet      one row per track in a set
bronze/runs/site=<site>/platform=<platform>/run=<runId>/quality.json            check results
bronze/runs/site=<site>/platform=<platform>/run=<runId>/_manifest.json          written last: the commit marker
```

- **Raw HTML is keyed by site and set id, not by platform.** A set can be listed on more than one
  source page; its page is stored once.
- **A re-fetch adds a new object** (`fetched=<new time>`); nothing is overwritten. Parse uses
  the newest successful fetch.
- **`runId`** is the UTC start time of the execution, `20261125T060000Z`, the same format as the
  silver `runId`. The Step Functions execution name is the `runId`, so a run's logs, files and
  manifest share one id.
- **Partition folders** (`site=…/platform=…/run=…`) follow the Hive convention, so Athena or
  DuckDB can query bronze directly later without moving it.

### 3. Tables
All tables are parquet. Text is UTF-8 and stored as scraped (no case changes, no trimming
beyond whitespace at the ends). Parsed fields sit next to their raw text, so a parsing mistake
can be seen and fixed later.

**Keys**
- `set_id = "<site>:<site_set_id>"`, e.g. `1001tracklists:1qp11qkk`. Unique per site, stable
  across runs. It replaces the name-based cache key and joins `sets`, `set_links` and
  `tracklists`. (A cross-site set id, for one set listed on two sites, is a silver concern:
  stage 6.)
- `site_set_id` comes from a scraped page and becomes part of storage keys and request URLs, so
  it must match `[A-Za-z0-9_-]{1,64}` (`is_safe_site_set_id`, `src/scrapers/models.py`). The parsers
  skip a set with any other id (a warning is logged) and `BronzeStore.html_prefix` refuses one.
  `check_key` (`src/storage.py`) also rejects `:` and the other characters Windows reserves, so a
  key can neither leave the `LocalStorage` root nor write an NTFS stream.
- `tracklists` key: `(set_id, track_position)`.

**`set_index`**: one row per set found by discovery in this run.

| Column | Type | Notes |
|---|---|---|
| `set_id` | string, not null | |
| `site`, `platform` | string, not null | e.g. `1001tracklists`, `BoilerRoom` |
| `site_set_id`, `set_url`, `set_title` | string, not null | `set_title` as shown in the listing |
| `listing_set_date` | date, null | the listing's "tracklist date" |
| `listing_ided_count`, `listing_track_count` | int, null | from "IDed / total" (`all/24` gives 24 / 24) |
| `discovered_at` | timestamp (UTC), not null | |
| `action` | string, not null | `fetch` (new), `refetch`, `skip` |
| `reason` | string, not null | the recheck rule that decided it, e.g. `new`, `listing_changed`, `open_ids_30d`, `frozen`, `complete` |

**`fetch_log`**: one row per fetch attempt, including failures.

| Column | Type | Notes |
|---|---|---|
| `set_id`, `set_url` | string, not null | |
| `fetched_at` | timestamp (UTC), not null | |
| `http_status` | int, null | null for network errors |
| `outcome` | string, not null | `ok`, `not_found`, `blocked`, `rate_limited`, `error`, `disallowed` (robots.txt, or a host that is not allowed), `challenge` (a bot-check page served with 200: not stored), `cache` (seeded from the legacy cache) |
| `html_key` | string, null | the stored page, when `ok` or `cache` |
| `payload_sha256` | string, null | of the decompressed body; spots unchanged re-fetches |
| `bytes` | int, null | |

**`sets`**: one row per parsed set.

| Column | Type | Notes |
|---|---|---|
| `set_id` | string, not null | primary key within a run |
| `site`, `platform`, `site_set_id`, `set_url` | string, not null | |
| `set_title_raw` | string, not null | the page's `h1`, as shown |
| `dj_raw` | string, null | the DJ part of the title, as shown; may hold several names ("A & B") |
| `dj_names`, `dj_urls` | list<string> | one entry per DJ artist link in the title |
| `set_date_raw` | string, null | as on the page |
| `set_date` | date, null | parsed ISO date; the URL's date is the fallback (warning `date_from_url`) |
| `event_raw` | string, null | the title after "@ <platform>", e.g. "x MLB StarBase Las Vegas, United States" |
| `genres_raw` | list<string> | the tracklist's genres |
| `duration_raw` | string, null | e.g. "1 hour 1 minute 19 seconds" |
| `track_count` | int, not null | number of rows in `tracklists` for this set |
| `ided_count` | int, null | the page's "IDed" figure |
| `full_id_count`, `partial_id_count` | int, not null | counted from `tracklists.id_status`; drive the recheck rules |
| `tracklist_hash` | string, not null | SHA-256 of the canonical `tracklists` rows of this set |
| `page_published_at`, `page_modified_at` | timestamp (UTC), null | when the tracklist page was posted / last edited |
| `posted_by` | string, null | the site user who created the tracklist |
| `source_html_key` | string, not null | the HTML this row was parsed from |
| `fetched_at`, `parsed_at` | timestamp (UTC), not null | |
| `parser_version` | string, not null | e.g. `1001tracklists@1`; bumped on every parser change |
| `bronze_schema_version` | int, not null | |
| `parse_warnings` | list<string> | e.g. `missing_date`, `no_tracks`, `ided_count_mismatch` |

**`set_links`**: zero or more rows per set.

| Column | Type | Notes |
|---|---|---|
| `set_id` | string, not null | foreign key to `sets` |
| `link_type` | string, not null | `youtube`, `soundcloud`, `mixcloud`, `apple_music`, `short_link`, … |
| `media_id` | string, null | the platform's own id (YouTube video id, SoundCloud track id) |
| `url` | string, null | canonical URL for YouTube / SoundCloud, else the player's embed URL (e.g. Mixcloud) |

**`tracklists`**: one row per track in a set.

| Column | Type | Notes |
|---|---|---|
| `set_id` | string, not null | foreign key to `sets` in the same run |
| `track_position` | int, not null | 1-based order on the page |
| `track_number_raw` | string, null | the number the site shows (can be blank or "w/") |
| `is_played_with` | bool, not null | a "w/" row: played on top of the previous track |
| `cue_seconds` | int, null | cue time as the site stores it; 0 often means "not set" |
| `site_row_id`, `site_track_id` | string, null | the row's `data-id` and the track's `data-trackid` |
| `track_text_raw` | string, null | the visible "Artists - Title (Remix)" text, as shown |
| `label_raw` | string, null | the label, as shown |
| `track_raw` | string, null | `track_text_raw [label_raw]`: the site's copy format; input to step 2 |
| `artist_raw` | string, null | the site's `byArtist` |
| `name_raw` | string, null | the site's `name` meta ("Artist - Title (Remix)"); what the legacy scraper stored as `TrackName` |
| `genre_raw`, `duration_raw` | string, null | |
| `track_url`, `label_url`, `original_track_url` | string, null | links, when the track has them (`original_track_url`: "rework / remix of") |
| `artist_names`, `artist_urls`, `artist_roles` | list<string> | every `/artist/` link in the track text, in order; role `artist`, `featured` (ft.) or `remixer` |
| `remix_type_raw` | string, null | the site's remix part, e.g. "Main Remix" |
| `id_status` | string, not null | from the visible text: `identified`, `partial_id` ("Artist - ID", "ID - Title"), `full_id` ("ID - ID") |
| `site_ided_flag` | bool, not null | the site's own `data-isided` marker; the page's "IDed" figure counts these (some fully named tracks lack it) |

**`_manifest.json`**
```jsonc
{
  "bronzeSchemaVersion": 1,
  "runId": "20261125T060000Z",
  "mode": "incremental",              // incremental | reparse
  "site": "1001tracklists",
  "platform": "BoilerRoom",
  "startedAt": "…", "finishedAt": "…",
  "gitCommit": "a870791",
  "parserVersion": "1001tracklists@1",
  "counts": { "discovered": 3012, "fetched": 48, "fetchFailed": 2, "parsed": 48, "tracks": 912 },
  "quality": { "status": "pass", "warnings": 3 },   // details in quality.json
  "files": { "sets": { "path": "sets.parquet", "rows": 48, "sha256": "…" },
             "set_links": { "path": "set_links.parquet", "rows": 70, "sha256": "…" },
             "tracklists": { "path": "tracklists.parquet", "rows": 912, "sha256": "…" } }
}
```

### 4. What the scrapers guarantee for every committed run
- **Commit marker:** a run exists for the consumer only when `_manifest.json` is present. It is
  written last, after every file it lists has been written and its row count and SHA-256 checked.
  A run without a manifest is an aborted run and is ignored (and removed after 7 days).
- **Raw is immutable:** objects under `bronze/html/` are never overwritten or edited.
- **Idempotent:** re-running a step with the same input gives the same output. A fetch whose
  page is already stored is skipped; a re-run of Parse overwrites only its own uncommitted run.
- **Keys:** `set_id` is unique in `sets`; `(set_id, track_position)` is unique in
  `tracklists`; every `tracklists.set_id` and `set_links.set_id` is in `sets`; positions are
  1..N with no gaps.
- **Nothing is dropped silently:** a page that fails to fetch is in `fetch_log`; a page that
  parses badly is in `sets` with `parse_warnings`. Counts in the manifest add up.
- **Provenance:** every row can be traced to its HTML (`source_html_key`), its parser
  (`parser_version`) and its run.
- **Deterministic parsing:** the same HTML and parser version give the same rows.

### 5. How the clean job reads bronze
The clean job reads the **current bronze view**, not just the newest run:
1. List committed runs (those with a `_manifest.json`) for the platforms it is configured for.
2. For each `set_id`, keep the rows from the run with the newest `fetched_at`; ties go to the
   newest `parser_version`, then the newest `runId`. A reparse run therefore replaces older
   parses of the same pages.
3. Join `sets` and `tracklists` on `set_id`, and map to the legacy columns `clean_br_data` expects:

| Legacy column | From bronze |
|---|---|
| `DJ` | `sets.dj_raw` |
| `Date` | `sets.set_date` (ISO) |
| `Artist` | `tracklists.artist_raw` |
| `TrackName` | `tracklists.name_raw` |
| `Number` | `tracklists.track_position` |
| `Genre` | `tracklists.genre_raw` |

   The extra columns (`set_id`, `site`, `platform`, `set_url`) are passed through, so silver
   can deduplicate across sites and the time filter (README TODO 10) can group by set.
4. Record every bronze `runId` read (and its manifest SHA-256) in the silver `_manifest.json`.
5. From the same view, write the silver **`sets_table`**, one row per set of the track table
   (with its `DJ` names, for search and joins): `sets` plus one
   YouTube and the short link from `set_links` (`build_sets_table()` in `src/silver_sets.py`,
   columns in `docs/data_dictionary.md`). The web map lists an artist's sets from it.

The mapping lives in one function, `load_bronze_set_lists()` in `src/utils/data_loading.py`,
next to the existing `load_raw_set_lists()`, so `clean_br_data` itself doesn't change.

### 6. Versioning
- **`bronzeSchemaVersion`** is the shape and meaning of the bronze tables. Any change bumps it.
  The reader rejects versions it doesn't know, with a clear error. During a change, old runs
  stay readable by a per-version mapping in the reader, or a reparse rewrites them.
- **`parserVersion`** is per site and changes whenever the parser's output can change. It is not
  a contract change; a reparse run applies it to all stored pages.
- **Run ids** (`runId`) identify one scrape; silver `runId` and `graphVersion` downstream each
  record what they were built from, so any graph can be traced back to the pages it came from.

### 7. Data quality (bronze)
Checks are code in `src/scrapers/quality.py`, results in `quality.json` and summarised in the
manifest. **Critical** failures stop the run before the commit; **warnings** are recorded.

| Check | Level | Rule |
|---|---|---|
| Run completed | critical | the run wasn't stopped by blocking (5 × 403 or 5 bot-check pages in a row) |
| Discovery found sets | critical | `discovered > 0` |
| Fetch success rate | critical (≥ 10 attempts), else warning | ≥ 90% of attempted fetches are `ok`; a lot of `blocked` / `challenge` means the site is refusing us |
| Pages parse | critical (≥ 10 pages), else warning | ≥ 95% of fetched pages give at least one track; a drop usually means the site's HTML changed |
| Keys and positions | critical | the guarantees in part 4 |
| Missing dates | warning | `set_date` null for > 2% of sets |
| Unidentified tracks | info | `id_status` counts per run |
| Parse warnings | info | counts per warning (`ided_count_mismatch`, `cache_encoding_lossy`, …) |
| Discovery count drop | warning | a full listing (`end_of_listing`) finds ≥ 95% of the sets the last committed full listing found; partial walks aren't compared |
| Unchanged re-fetches | info | of the sets fetched before, how many came back with the same `tracklist_hash` (and how many sets are new); a rising share means the recheck rules fetch too often |

The last two compare with the committed runs (`_previous_runs` in `src/scrapers/cli.py`: the
manifests, and the `sets` tables the plan step reads anyway); added 2026-12-14.

### 8. Retention
- `bronze/html/`: kept forever (small, and the only copy of the source). S3 versioning on.
- `bronze/runs/`: kept forever for committed runs; uncommitted runs deleted after 7 days.
- Migration: the existing `1001_tracklist_htmls/` cache is uploaded once into `bronze/html/`
  (with `fetched=` set to each file's modified time) and parsed by a first reparse run, so the
  history never needs scraping again.
  - Each cached page's `<link rel="canonical">` gives its set URL and id, so no name matching
    is needed.
  - The legacy scraper wrote the cache as **cp1252** with `errors="replace"` (Windows default),
    not UTF-8: decode it as cp1252. Characters outside cp1252 were already lost as a literal
    `?` (a likely source of the `?` names in the data dictionary). The migration re-encodes the
    pages as UTF-8, records `cache_encoding_lossy` when a page has such `?`s in artist or track
    text, and the recheck plan re-fetches those pages once.
  - 24 of the 54 cached pages in this worktree were the site's bot-check page ("Please wait,
    you will be forwarded…"), cached because they came with HTTP 200. Seeding skips them, so
    those sets are fetched as new. Done 2026-12-06: 30 sets, 721 tracks.

---

## Implementation plan

| # | Stage | Outcome | Status |
|---|---|---|---|
| 1 | ~~Make the current scraper safe~~ | Replaced (2026-12-06): the scraper is rebuilt in `src/scrapers/` instead; the legacy script and its committed cookie are deleted at the end of stage 3 | |
| 2 | Pure parser | `models.py`, `parse` and `parse_index` for 1001tracklists, fixture tests | done 2026-12-06 |
| 3 | Bronze store, discovery, recheck, CLI | The bronze contract written locally under `data/raw/bronze/`; cache seeded; clean job reads it | done 2026-12-06 (first full walk not yet run); legacy script deleted 2026-12-14 |
| 3b | Track string processor (step 2) | `track_parser.py` with golden tests; output in `data/processed/` | done 2026-12-06 |
| 4 | AWS: Lambdas and Step Functions | Scheduled scraping into S3 bronze, via IaC | applied 2026-12-08; first batch hit the site's access limit (2026-12-09); limit handling, daily budget (100) and account cookie applied 2026-12-10 (51 pages logged in); daily schedule on 2026-12-14, BoilerRoom only |
| 5 | More platforms and sites | A second station live; livetracklist ported as the second site adapter | stations added 2026-12-08 (Mixmag, HOR, ADE, TheLotRadio, KioskRadio); livetracklist dropped 2026-12-14 |
| 6 | Match sets across sites, supplement 1001tracklists | A set on two sites counts once; ryser.id / Brizm fill gaps in the 1001tracklists record | |

### Stage 1: make the current scraper safe
Small edits to `src/data_crawlers/scrape_live_1001tracklist_data.py`; no restructuring.
- Remove the cookie and the browser-imitation headers; send an honest User-Agent naming the
  project. Rotate nothing: the cookie is a browser session, so log that browser out.
- Remove `status_code = -1`; when the request fails, fall back to the saved index **and log it
  as an error**.
- Make every failed set visible: record set name, URL and status in a failures list written next
  to the CSV, instead of empty DataFrames or `AttributeError`.
- Cache key: use the 1001tracklists set id from the URL, not the stripped name.
- Move `logging.basicConfig` under `if __name__ == "__main__":`.
- **Check:** run on the existing cache (no network). The row count matches the current
  `tracklist_1001_set_lists.csv` and the failures list is empty or explained.

### Stage 2: pure parser
- `src/scrapers/models.py` and `src/scrapers/sites/onethousandone.py` with a pure
  `parse(html, set_ref) -> ParsedSet` (the bronze `sets`, `set_links` and `tracklists` rows)
  and `parse_index(html) -> list[IndexEntry]` (source page and AJAX responses).
- `tests/fixtures/scrapers/`: saved pages, gzipped: a recent set (partial ID, rework link,
  multiple artists), an older cached set with "w/" and "ID - ID" rows, an index page.
- `tests/test_scrapers_parse.py`: expected rows for each fixture; positions 1..N; ID status;
  links; warnings.
- **Check:** parsing every cached page gives the same row count as the legacy CSV.

### Stage 3: bronze store, discovery, recheck and CLI (all local)
- `discover` (source page + `/ajax/get_data.php` pages) and `fetch` for 1001tracklists;
  `platforms.py`; `http.py`; `recheck.py` (the recheck rules, a pure function with tests).
- `bronze_store.py` writing the layout in contract part 2 to `data/raw/bronze/` (local) or
  `s3://` (same code path).
- `quality.py` with the checks in part 7.
- `cli.py` with four commands:
  - `run [--max-fetches N] [--force ID …] [--listing-count N] [--dry-run]`:
    discover → plan → fetch → parse → quality → commit; `--dry-run` prints the plan only.
  - `seed-cache [--cache-dir …]`: the one-off migration of the legacy cache (set ids from each
    page's canonical link).
  - `seed-index [--index-file …]`: records a saved listing page's sets into the backlog.
  - `reparse`: re-parses every set's newest stored page with the current parser; run it after
    every `PARSER_VERSION` bump.
- `load_bronze_set_lists()` in `src/utils/data_loading.py` (contract part 5), and a
  `--raw-source bronze` option in `src/main.py`.
- Tests: store round trip on a temp folder; commit marker (a run without a manifest is
  invisible); current-view selection (newest fetch wins); `moto` for the S3 path.
- **Check:** `uv run python -m src.main --raw-source bronze` gives the same cleaned parquet
  (row count, artist count) as the CSV path, apart from the extra columns.

### Stage 3b: track string processor (step 2)
`src/scrapers/track_parser.py`: `uv run python -m src.scrapers.track_parser` reads the bronze
current view and writes `data/processed/tracks_parsed.parquet` (one row per track) plus
`tracks_parsed_review.csv` (low-confidence rows).

- **Used by the clean job (2026-12-08):** `src.main --raw-source bronze` parses the rows it
  loaded (and refreshes `tracks_parsed.parquet`), then `clean_data(..., parsed_tracks=…)`
  (`apply_parsed_tracks` in `src/clean_br_data.py`) takes `Artist0..N` (main artists only),
  `RemixOrEdit0..N` (remixers) and `TrackName` (title + version) from high/medium parses,
  joined on `(set_id, Number)`. Featured ("ft.") artists go to `FeaturedArtists` (joined by
  " | "): kept on the row for display (e.g. edge details), never graph nodes. Low-confidence
  rows and the legacy CSV path keep the regex split; `track_parse_confidence` records which
  rows used the parse.
- **Bronze never reaches silver by accident:** `src.main --raw-source bronze` refuses to run
  without `--write-silver`. Check first with `uv run python -m src.check_bronze_clean`
  (writes nothing): it parses and cleans bronze, runs the silver quality checks against the
  latest silver run, compares the sets both hold, and builds the web graph in memory through
  the contract checks.
- **First check (2026-12-08, 35 sets / 876 rows):** graph builds with no contract problems
  (750 nodes, 1,358 edges); 25 sets also in silver, median artist overlap 0.875, none below
  0.5; 53 rows carry featured artists. The only failing silver check is `row_count_drop`
  (bronze is partial until the backfill).
- **Unreleased IDs stay in silver (decided 2026-12-08):** rows with `id_status` `full_id` /
  `partial_id` ("ID - ID", "Artist - ID") mean a track was played but not identified. They
  are kept (shown as "ID - ID" in track details), never become nodes (their unknown names
  are null), and don't count towards the silver null-rate checks (`silver_quality.py`,
  `UNIDENTIFIED_STATUSES`; 137 such rows in the first check).

- **Grammar:** `<artists> [ft. <featured>] - <title> [(<parenthetical>)]* [[<label> / …]]`.
  Labels come off first (they can hold " - " or a parent label in parentheses).
- **The site's hints anchor every step:** `byArtist` picks the artist/title dash and supplies
  canonical artist names when they line up one-to-one with the text ("Delete (AU)",
  accents lost in the legacy cache restored); `remixValue` (`remix_type_raw`) marks the
  version parenthetical and catches types no keyword list would ("Clean Radio Tool",
  "2022 Rework"); `label_raw` gives the labels. Without hints, a keyword grammar
  (type words + qualifiers: "Main Remix", "Extended Mix", "VIP") does the same, at `medium`
  confidence.
- **Output columns:** `artists`, `featured_artists`, `title` (non-version parentheticals kept:
  "Bang Bang (My Baby Shot Me Down)"), `version_raw`, `remixers`, `remix_type`, `remix_kind`
  (remix, edit, mix, rework, bootleg, vip, dub, acapella, mashup, tool, …), `labels`,
  `artist_is_id`, `title_is_id`, `remixer_is_id`, `is_mashup`, `parse_rules`, `warnings`,
  `confidence`, `processor_version`.
- **Names** split like the clean job (`&`, `and`, `x`, `b2b`, plus `,` and `vs.`; spaces
  required; never before "the"; never inside `no_split_names.txt`). Duos such as
  "Waze & Odyssey" split unless listed there.
- **Tests:** `tests/test_track_parser.py` with 41 hand-labelled golden cases
  (`tests/fixtures/scrapers/track_parser_golden.json`), real strings plus synthetic edge cases.
- **First run (2026-12-06, 876 tracks):** 771 high, 105 medium (rows without site hints, mostly
  "ID - ID"), 0 low.
- Not yet: feeding these columns into `clean_br_data` (it still splits `TrackName` itself);
  that is a separate, agreed change.

### Stage 4: AWS (drafted 2026-12-08)
- **Shape:** one Lambda package, three handlers (`src/scrapers/aws_lambda.py`), driven by a
  Step Functions state machine; the same three steps a local run uses
  (`plan_step` → `fetch_step` per page → `commit_step` in `src/scrapers/cli.py`). The only
  state between steps is `RunState` (cursor, bot-check/403 streak, aborted, done) plus the
  run's work files `bronze/runs/…/run=<id>/_work/{plan.json, fetch/<n>.json}`.
- **Why a loop, not a Map of pages:** the crawl delay must hold across Lambdas, and the run must
  stop early (5 bot-check pages or 403s in a row; the site's access limit). A `Wait 10 s` →
  `fetch` → `Choice` loop does both; a Map can't stop early. Platforms run one at a time in an
  outer loop whose workflow variables carry the **request budget** (below) from platform to
  platform. A failed platform, or the access limit, stops the rest; the execution then fails,
  which fires the alarm.
- **Terraform:** `infra/pipeline/scraper.tf` (Terraform: open decision 1 settled by the existing
  stacks). Package uploaded to `s3://<private>/artifacts/scraper-lambda.zip` (63 MB zipped: over
  Lambda's 50 MB direct-upload limit); three arm64 python3.13 Lambdas; a role limited to
  `bronze/*` (+ `s3:ListBucket`, so missing keys read as 404); a STANDARD state machine
  (JSONata); an EventBridge Scheduler schedule, daily 03:00 London, **created disabled**
  (`scraper_schedule_enabled`); an alarm on `ExecutionsFailed` to the `deepsets-alerts` topic.
- **Package:** `uv run python -m src.build_scraper_lambda` → `build/scraper-lambda.zip`: the
  1001tracklists code only, the `scraper` dependency group at the locked versions (pandas 3.1,
  pyarrow 26; `manylinux_2_28` wheels), trimmed to 194 MB unzipped (limit 250), and
  `_build_info.json` with the git commit for the manifests.
- **Cost:** ~$0.35 a month at 100 requests a day (state transitions; Lambda within the free
  tier); Wait states are free.
- **Check (after apply):** one execution by hand with `{"platforms": ["BoilerRoom"],
  "max_fetches": 5}`: 5 pages in `bronze/html/`, a committed run with `quality.json` passing.
  Done 2026-12-08. Then the clean-job check on S3 bronze:
  `uv run python -m src.check_bronze_clean --s3 <bucket>` (read-only, nothing downloaded):
  passed 2026-12-08 apart from the expected `row_count_drop`.

#### The site's access limit (first backfill batch, 2026-12-08/09)
The first 700-page batch (run `20261208T230651Z`) ran for 24 h and was not committed: 331 pages
ok, 369 failed. `src.scrapers.fetch_timeline` showed the pattern: every block of successes is
46–48 pages (~8.5 min), then HTTP 401 (and later 206) for 2–8 hours, then another ~48.
1001tracklists gives an anonymous visitor ~48 set pages, then asks it to log in. The client
treated 401/206 as transient errors (4 tries with 30/60/120 s back-off) that never counted
towards the stop rule, so it kept asking for a day (~1,400 refused requests).

Fixes (2026-12-10):
1. **Stop at the first limit answer.** 401, 206 and 429 from 1001tracklists are `limited`:
   never retried, and the run stops (`RunState.limit_reached`). A listing request that hits
   the limit stops the run before any page. Only 5xx and network errors are retried. (Opt-in
   per client, `PoliteClient(limit_statuses=...)`: ryser.id and Brizm keep their back-off.)
2. **Keep what was fetched.** A limit stop commits the pages before it; the `limited` answer
   isn't counted as a failed page, and `quality.json` records it (`site_limit_reached`,
   warning). The state machine still fails the execution (`SiteLimitReached`) as the alert.
3. **One request budget per execution, shared across platforms** (default 100, listing requests
   included; `--budget` locally, `"budget"` on AWS). Each platform gets an even share of what's
   left, minus its listing request; unused shares roll forward. The schedule is daily.
4. **Recover without requests:** `cli recover --run-id <id>` commits an uncommitted run's `ok`
   pages as a new run (for the 331 pages of the failed batch).

Whether the allowance resets on a timer or followed the Lambda onto a new IP address is unknown;
we don't rely on either (getting a fresh allowance from new addresses would be working around
the limit, which the site's terms rule out). The budget was 40 (under one allowance), raised
to 100 on 2026-12-10: anonymously each daily run stops at the limit after ~48 pages (one
401, pages kept) and alerts with `SiteLimitReached`; with an agreed account it may get all 100.

#### Backfill (replanned 2026-12-10)
The daily schedule *is* the backfill: the planner puts unfetched sets first, newest first, so
each day continues where the last stopped.

| | Value | Why |
|---|---|---|
| Size (dry run 2026-12-08) | ~5,550 pages: BoilerRoom 1,475 to fetch (1,492 listed; 331 recoverable), Mixmag 482, HOR 452, ADE 2,785, TheLotRadio 317, KioskRadio 39 | |
| Rate | budget 100 requests a day; anonymously ~48 pages before the limit stops the run | the run stops at the first 401, so going over costs one refused request a day |
| Time | anonymously: Boiler Room ~3.5 weeks (with only `BoilerRoom` in `scraper_platforms`), everything ~3.5–4 months; at 100 a day: ~2 months in all | |
| Order | BoilerRoom alone first, then all platforms | Boiler Room replaces the legacy silver input |
| Cost | ~$0.35 a month | |

Steps:
1. **Once:** recover the failed batch's 331 pages (`cli recover --s3 <bucket>`), and copy the
   local 1001tracklists bronze to S3 (`aws s3 sync`, no `--delete`), so neither is fetched again.
2. **Enable the schedule** with `scraper_platforms = ["BoilerRoom"]`; once Boiler Room has no
   new sets, set the full list.
3. **Now and then:** `check_bronze_clean --s3 <bucket>`. A daily `SiteLimitReached` alert is
   expected while scraping anonymously at budget 100; check with `fetch_timeline` that each
   run stopped after one refused request. Lower `scraper_budget` to 40 to stay under the limit
   (and quiet the alert).
4. **Done when** a dry run shows no new sets for any station. Then write silver from S3 bronze
   (`src.main --raw-source bronze --s3 <bucket> --write-silver`, after
   `check_bronze_clean --s3 <bucket>` passes; `--s3` added 2026-12-14).

#### Logging in with an account (1001tracklists agreed 2026-12-10; applied 2026-12-10)
The 401 says "log in to see more", so an account's session cookie should lift the limit.
Only with 1001tracklists' OK (their terms, §4, rule out automated requests, and logging in to
get past a limit we were shown is circumventing it unless they agree): they agreed on
2026-12-10. How it works:
- **A dedicated account** for the scraper, named for the project, not a personal one; the honest
  User-Agent stays. Budget and crawl delay set to whatever they allow, not "as fast as possible".
- **The cookie, not the password:** log in by hand in a browser, copy the session cookie. No
  automated log-in (storing a password, posting the log-in form): more fragile, and more than
  they agreed to.
- **Storage:** an SSM Parameter Store `SecureString` (`/deepsets/scraper/1001tracklists-cookie`;
  free, encrypted with the AWS-managed `aws/ssm` key), **created by hand** with
  `aws ssm put-parameter --overwrite` (runbook S). Not a Terraform resource: Terraform reads a
  parameter's value into its state file, even with `ignore_changes`. Terraform only passes the
  name to the Lambdas (`COOKIE_PARAMETER`) and grants `ssm:GetParameter` on that one parameter
  plus `kms:Decrypt` through SSM for it (role policy and the `deepsets-scraper-boundary`). A
  missing parameter means anonymous. Locally: `TRACKLISTS_COOKIE` in the gitignored `.env`.
- **Client:** `PoliteClient(cookie=..., cookie_host="www.1001tracklists.com")` adds the
  `Cookie` header to requests for that host only, per request (never on the session); the
  pasted value is cleaned (BOM, whitespace, a `Cookie:` prefix). Never logged: the logs show
  URLs and statuses, and "logged in" / "anonymous".
- **Expiry:** session cookies expire. A limit answer while the cookie is sent stops the run the
  same way, and `limit_reached` (so the `SiteLimitReached` alert) says the cookie has probably
  expired and how to renew it. Lambdas read the parameter on a cold start.
- **Bronze:** logged-in pages carry the account name (and maybe tokens) in the page header. The
  bucket is private and the parser ignores the header, but such pages are never used as test
  fixtures without scrubbing.
- **Cost:** none (standard SSM parameters are free).

### Stage 5: more platforms and sites
- Add the next station's config entry; check its parse warnings on a sample before the full run.
- **Check:** the quality report per platform and per site; new artists appear in the graph
  export; sets found on more than one site are counted by stage 6.

#### livetracklist dropped (2026-12-14)
Checked 2026-12-14 (3 requests, honest User-Agent):
- **Robots:** our User-Agent may read `/tracklist/` and `/source/`; `/api/`, `/ajax/`,
  `/search` and filter URLs are disallowed; no crawl delay. GPTBot, ClaudeBot, CCBot,
  Google-Extended and other AI crawlers are blocked by name. No terms page.
- **Discovery would be easy:** one `sitemap.xml` (24,204 tracklists with `lastmod`); 139 URLs
  match `boiler-room` / `boilerroom` (2015 onwards).
- **But anonymous visitors see only the first 10 tracks of a set:** the page header gives the
  full count (e.g. `42/59`), rows 1-10 are in the HTML, the rest is a blurred placeholder and
  a "Full Tracklist" link to `/premium` (`window.__APP__`: `isLoggedIn`/`isPremium` false).
  Sign-up isn't open, so even an account isn't an option; going past the paywall would be
  circumventing it.
- At most ~1,400 truncated track rows, while 1001tracklists, ryser.id and Brizm give full
  tracklists. Not worth an adapter: the legacy script (`src/data_crawlers/`, whose output
  nothing read) and `PATHS.raw.live_tracklist_set_lists` are deleted.
- **Reconsider** only if livetracklist opens sign-up or agrees to access (see stage 6).

### ryser.id (supplementary site, drafted 2026-12-06)
ryser.id identifies tracks from a set's audio (machine identification, not a human-written
tracklist) and scans the big YouTube channels daily. It fills gaps for **new** sets; it does
not cover the back catalogue (0 of 27 sampled Boiler Room sets from 2010–2024; its library
starts in 2026). About half of a set is identified by time (median ~16 tracks per hour).
- **Access:** free public read API, no key (`https://ryser.id/developers/api`):
  `GET /api/public/search?q=&limit=50` (newest first, max 50, no paging) and
  `GET /api/public/sets/<uuid>` (matched rows only, with BPM and key). 60 requests a minute per
  address. `robots.txt` disallows `/api/` for crawlers while the developers page invites
  scripts to read `/api/public/`; `RyserClient` allows `/api/public/` only, at one request
  every 2–3 s.
- **Code:** `src/scrapers/sites/ryser.py` (sources, `discover`, pure `parse`),
  `src/scrapers/ryser_run.py` (runner over every ryser platform, same bronze layout and
  quality checks), `tests/test_scrapers_ryser.py` (synthetic fixtures only).
- **Platforms:** `BoilerRoom`, `HOR`, `Mixmag` (matched on uploader), `ADE`, `Awakenings`,
  `Creamfields` (matched on title; `ADE` as a whole word). `SECTION.` has no sets on ryser.id
  yet and is commented out. Weekly runs use one query per platform; `--full` adds backfill
  queries to reach past the 50 cap.
- **Schedule:** weekly. Local: `uv run python -m src.scrapers.ryser_run`; on AWS, one more
  entry in the weekly schedule once stage 4 exists.
- **Keys and mapping:** `set_id = "ryser:<uuid>"`; `set_url` is the public page
  (`https://ryser.id/s/<uuid>`), the API url is derived from it; `set_links` holds a `ryser`
  link and the YouTube source link (`media_id` = video id, the join key for stage 6).
  No set date (`set_date` null); `page_published_at` is when the analysis finished;
  `posted_by` is `library` or `community`. Artist credits stay one string (`"A & B"`).
- **Terms and privacy:** link back to ryser.id wherever the data is shown; never republish
  whole tracklists as our own database; never present the identifications as ours. Bronze is
  gitignored (`data/raw/bronze/`) and only ever in the private bucket; test fixtures are
  synthetic; every manifest carries `attribution`. The public graph keeps derived edges only
  and must credit ryser.id (open decision 6).
- **To do:** fold `ryser_run.py` into `cli.py` once `cli.py` picks the adapter by
  `platform.site`; BPM/key bronze columns (contract change, then a reparse: the raw payloads
  keep them); raw payloads are JSON stored under the `html/` key layout (`.html.gz`).
- **Clean-step reader:** `load_bronze_sources(ryser_sources())` (`src/utils/data_loading.py`)
  reads every ryser platform and keeps one copy per `set_id` (`platforms` lists all, e.g.
  `ADE|Awakenings`). `clean_data` runs on it, but silver rejects it today: `Date` is null by
  decision (2026-12-06) until ryser sets are joined to 1001tracklists dates, which fails the
  critical `not_null:Date`/`date_iso` checks and makes the `(DJ, Date, Number)` track key
  collide. **Decided 2026-12-07: ryser stays out of silver** (not wired into `src/main.py`)
  until its sets are matched to 1001tracklists dates; silver's rules are unchanged.

### Brizm (supplementary site, drafted 2026-12-06)
brizm.dev's "Track ID" hubs list machine-identified tracklists of YouTube DJ sets (like
ryser.id: identified from the audio, with BPM and key), about 3,900 sets over 10 platform hubs.
Unlike ryser.id it covers the back catalogue (Boiler Room sets back to 2010s uploads).
**Not usable downstream yet:** its pages have no set date (see "Set date join", below).
- **Access:** no tracklist API (the paid `developers.brizm.dev` API is audio analysis only), so
  this is a polite HTML scraper. `robots.txt` allows `/trackid/` (it disallows only `/legal`;
  no `Crawl-delay`). Terms §4: no overloading the service with automated requests or scraping,
  no redistributing its output as a competing service. We use `PoliteClient` defaults: one
  request at a time, 8–12 s apart, back-off on 429/5xx, stop after five 403s or five pages
  without a tracklist in a row.
- **Platforms (config, `HUBS` in `src/scrapers/sites/brizm.py`):** `BoilerRoom` (310 sets),
  `Mixmag` (1,074), `Awakenings` (207, includes the Awakenings ADE sets). HÖR and SECTION. are
  not on Brizm. The other hubs (Cercle, Anjunadeep, Insomniac, Keep Hush, Afterlife,
  Tomorrowland, YouTube) are one config entry each.
- **Discovery:** hub pages `/trackid/sets/<hub>/`, `/page/<n>/` (100 cards each) are ordered by
  popularity, not date, so every run reads every hub page (4 / 11 / 3 requests). No
  `listing_*_count`: the cards show a track count but no identified count.
- **Set page → bronze:**
  - `site_set_id` = the URL slug; `set_id = "brizm:<slug>"`.
  - `dj_raw` = the page's `h1` (Brizm's DJ field; for some sets it is the whole video title,
    e.g. "Maceo Plex Boiler Room Berlin DJ Set"). `event_raw` = `p.set-hero-sub`.
  - `set_date` null with warning `no_set_date`. `page_published_at` = JSON-LD `uploadDate`
    (when Brizm added the set). `duration_raw` = seconds.
  - Tracks from the visible list (`div.set-track`), which includes "Unidentified Track" rows,
    so positions match the site. Artist and title from the embedded JSON
    (`script#set-track-data`). Identified: `track_raw` = `name_raw` = "Artist - Title",
    `cue_seconds` from the timeline, `track_url` = the first store link (Beatport, else Apple
    Music) without its affiliate parameters. Unidentified: `ID - ID`, `artist_raw` "ID",
    `id_status` `full_id`, as on 1001tracklists.
  - `set_links`: `brizm` (the set page) and `youtube` (`media_id` = video id: the join key).
  - BPM, key, Camelot key, year and album stay in the stored HTML until the BPM/key contract
    change (shared with ryser.id), then a reparse adds them.
- **Recheck:** with no set date, a set with an unidentified track is `frozen` after its first
  fetch and a fully identified one is `complete`: each set is fetched once. `--force <slug>`
  re-fetches one.
- **Code:** `src/scrapers/sites/brizm.py` (config, `discover`, pure `parse`),
  `src/scrapers/brizm_run.py` (runner, mirrors `ryser_run.py`), `tests/test_scrapers_brizm.py`
  (synthetic fixtures only). Run: `uv run python -m src.scrapers.brizm_run [--platform …]
  [--dry-run] [--max-fetches N]`. First load is about 1,600 sets: at the default cap of 150 per
  hub per run, that takes a few runs (~25 min per 150 fetches).
- **Terms and privacy:** as ryser.id: bronze private, every manifest carries `attribution`
  and `limitations`, the published graph credits Brizm (open decision 6 applies).
- **Clean job:** `load_bronze_set_lists()` reads `1001tracklists` only, so Brizm rows never
  reach silver until the set date join exists.

#### Set date join (built 2026-12-07; Brizm and ryser.id)
`src/set_dates/`: dates the sets of an undated site by matching them to dated sets on the same
platform. References: the 1001tracklists bronze current view (with YouTube ids, DJ links,
events) plus the legacy 1001tracklists CSV (767 Boiler Room sets, 2010–2024-10; DJ, date,
tracks; no ids). Silver-side work: bronze is only read.

```
uv run python -m src.set_dates --site brizm [--platform BoilerRoom …] [--no-youtube] [--no-legacy]
uv run python -m src.set_dates --site ryser
```

Output: `data/processed/set_dates/site=<site>/set_dates.parquet` (one row per set: `set_date`,
`method`, `confidence`, `ref_set_id`, `ref_dj`, `name_score`, `track_overlap`,
`overlap_ratio`, `candidates`, `note`, `youtube_published_at`, `candidate_date`) and
`summary.json` (counts per method, the YouTube lookups, and the fuzzy-vs-video-id check).

Rules, first that holds wins (`src/set_dates/match.py`):

| Method | Rule | Confidence | Sets `set_date` |
|---|---|---|---|
| `video_id` | shares a YouTube video id with a dated set | high | yes |
| `dj_tracks` | the reference's DJ names (≥ half) appear in the set's title / DJ / event text, the reference's event (if any) shares a word with it, and ≥ 4 shared tracks, or ≥ 3 at ≥ 15% of the shorter list | high | yes |
| `tracks_only` | ≥ 4 shared tracks at ≥ 25% of the shorter list, any DJ name | medium | yes |
| `youtube_upload` | YouTube Data API upload date (`youtube.py`), when no rule above holds | medium | yes, flagged "upload date, not the performance date" |
| `dj_only` | DJ name (and event, if the reference has one) match, no shared tracks | low | **no**: `candidate_date` only, for manual review |
| `none` | nothing, or two equally good candidates on different dates (`note`: ambiguous) | | no |

- Tracks are compared by the normalised title core ("Artist - Title (Mix) [Label]" → "title").
- Once a video's upload date is known, fuzzy references dated more than 7 days after the upload
  are ruled out.
- **YouTube Data API** (`src/set_dates/youtube.py`): `videos.list`, 50 ids per call (1 quota
  unit; free quota 10,000 a day), key from `YOUTUBE_API_KEY` (Secrets Manager on AWS), never
  logged or cached. Answers are cached in `data/processed/youtube_videos.json`, so re-runs
  spend no quota. Without a key the step is skipped. We use the API, not YouTube pages: their
  terms forbid scraping.

**Results (2026-12-07, no YouTube key yet):**

| Site / platform | Sets | video_id | dj_tracks | tracks_only | **dated** | dj_only (candidates) | none |
|---|---|---|---|---|---|---|---|
| Brizm BoilerRoom | 310 | 8 | 83 | 3 | **94 (30%)** | 39 | 177 (18 ambiguous) |
| ryser.id (all six platforms) | 319 | 1 | 5 | 0 | **6 (2%)** | 4 | 309 |

- **Check:** on all 8 Brizm sets dated by video id, the fuzzy rules alone picked the same
  set. A review of the first run tightened `dj_tracks` (2 shared tracks was letting through
  other sets by the same DJ, since DJs replay their signature tracks: e.g. a 2020 "Streaming
  From Isolation" set matched to 2019) and stopped `dj_only` from setting a date (about half
  of the sample was another set by the same DJ).
- **Why ryser.id is low:** its library starts in 2026 and the dated references stop in
  October 2024 (the legacy CSV) plus 35 bronze sets. The full 1001tracklists walk (stage 3)
  adds newer, video-id-bearing references and should lift both sites; rerun after it.
- **Next:** with a YouTube key, the 177 + 39 undated Brizm sets get at least an upload date;
  Mixmag has no dated references until its 1001tracklists platform (added 2026-12-08) has
  been scraped; Awakenings has none on 1001tracklists, so the upload date is its only route.
- Not yet read by the clean job: wiring `set_dates.parquet` into silver (only `set_date` from
  `high` / `medium` rows) is the next step, together with stage 6.

### Stage 6: match sets across sites, then supplement 1001tracklists (silver)
Two steps, not just de-duplication:
1. **Match.** Link each ryser.id / Brizm set to its 1001tracklists set (the same set on two
   sites). Keys: `(normalised DJ, set_date, platform)` plus track overlap; the set date join
   (`src/set_dates/`, video id first) supplies the dates the other sites lack. Output a mapping
   table (1001tracklists `set_id` ↔ other site's `set_id`, match method, confidence); a set
   counts once.
2. **Supplement.** 1001tracklists stays the primary record. Matched sets gain what the other
   sites add, e.g. ryser.id's machine-identified tracks filling 1001tracklists' unreleased IDs
   or missing rows. Sets only on ryser.id / Brizm are added once they have a `set_date`. Every
   row keeps its source site (ryser.id credited wherever shown).
- A silver concern (the clean job), relying on the bronze columns from stage 3 and the
  backfill (few matches until it lands).
- **Other sites, later:** livetracklist was dropped in stage 5 (10 tracks per set without a
  paid plan; robots.txt blocks AI crawlers). When the silver tables are aggregated across
  sites, consider it again only if that changes; its set date, DJ, venue and first tracks
  would still help matching.
- **Check:** match stats (matched / unmatched per site, method mix), rows supplemented per
  site, and a threshold on how many sets may collapse.

---

## Open decisions
1. ~~**Infrastructure as code:**~~ Terraform (the existing `infra/` stacks); the scraper is
   `infra/pipeline/scraper.tf`.
2. ~~**livetracklist:** port it as a second adapter, or delete it.~~ Kept (2026-11-26), then
   dropped (2026-12-14): 10 tracks per set without a paid plan (stage 5).
3. ~~**First stations after Boiler Room:**~~ Decided 2026-12-08: Mixmag (Lab), HÖR, ADE, The Lot
   Radio and Kiosk Radio, all 1001tracklists sources.
4. **Bronze in Postgres as well?** This design keeps bronze as parquet in S3, matching the
   silver layout in `backend_deisgn.md`. Loading it into Postgres bronze tables is only worth it
   when something needs SQL over it at request time; Athena or DuckDB can query the parquet
   until then.
5. ~~**Site permission:**~~ Settled 2026-12-10: Logged in, the allowance is still
   ~50 pages a day (run 20261210T174638Z: 51 pages, then 206); a higher allowance or a data
   export could still be asked for.
6. **ryser.id attribution in the published graph:** how the front end credits ryser.id and
   links its set/track pages (a graph contract change: `src/export_web_graph.py`,
   `web/src/datasource/contract.ts`, the front-end doc), and whether to email hello@ryser.id
   about the project (higher limits, bulk export).
7. **Brizm set dates:** whether `youtube_upload` dates are good enough to publish (they are an
   upload, not a performance date), and whether to ask Brizm for permission or a data export
   before the data is published in any form.

## Decision log
| Date | Decision |
|---|---|
| 2026-11-25 | Scrapers split into discover / fetch / parse per site, channels as config, Lambda + Step Functions (Distributed Map; rate limits and retries in the state machine). Bronze contract: immutable raw HTML keyed by site set id, per-run parquet (`set_index`, `fetch_log`, `sets`, `set_tracks`) committed by `_manifest.json`; the clean job reads the current view. |
| 2026-11-26 | livetracklist kept: ported as the second site adapter in stage 5 (sitemap discovery, pure parser, fixture tests); the legacy script is deleted once the adapter passes the bronze checks. |
| 2026-12-06 | 1001tracklists scraper rebuilt in `src/scrapers/` (stage 1 dropped). `channel` renamed `platform` (`BoilerRoom`); tables `sets`, `set_links`, `tracklists` joined on `set_id = "<site>:<site_set_id>"`; track links, ids and the raw track string (`track_raw`, the site's copy format) kept. Recheck rules: listing change, then age-based backoff for sets with open IDs, frozen after 3 years or 3 unchanged re-fetches. Local bronze root `data/raw/bronze/`. Discovery pages through `/ajax/get_data.php` (allowed by robots.txt, `Crawl-delay: 8`). Track strings are split by a rule-based parser with golden tests (step 2), not an LLM. |
| 2026-12-06 | ryser.id added as a supplementary site (machine-identified tracklists through its free public API), weekly, for Boiler Room, HÖR, Mixmag, ADE, Awakenings and Creamfields. Its data stays private (bronze gitignored, private bucket) and is credited to ryser.id wherever it is shown. |
| 2026-12-06 | Brizm added as a supplementary site (polite HTML scraper; no tracklist API) for Boiler Room, Mixmag and Awakenings. BPM/key kept in the raw HTML only. No set date on Brizm: `set_date` null, and the data is not used downstream until a set date join (YouTube video id first) exists. |
| 2026-12-08 | 1001tracklists platforms added: Mixmag (Lab), HÖR, ADE, The Lot Radio, Kiosk Radio. Config entries only (one listing request per source id); names match ryser.id's so stage 6 can match across sites. A set listed by two sources is kept under both platforms and de-duplicated on read. |
| 2026-12-08 | Stage 4 runtime: Lambda + Step Functions (chosen over a scheduled GitHub Actions job and Fargate). A Wait → fetch → Choice loop per platform paces the requests and stops early; platforms run one at a time. Built and testable now, schedule created disabled until 1001tracklists has been asked (open decision 5). |
| 2026-12-10 | 1001tracklists allows an anonymous visitor ~48 set pages, then 401/206 for hours. The scraper stops at the first limit answer (401/206/429, no retries), commits what it fetched, and works within one request budget per execution shared across platforms (40, raised to 100 the same day; daily schedule). Backfill = the daily schedule (~4–5 months) unless the site allows more. Logging in with an account only with the site's written OK (cookie in SSM, never the password). |
| 2026-12-07 | Set date join built (`src/set_dates/`, one script for Brizm and ryser.id): video id, then DJ + tracks / tracks only, then YouTube upload date (API client ready, no key yet); DJ-only matches give a `candidate_date`, never a `set_date`. First Brizm Boiler Room load: 310 sets, 94 dated. |
| 2026-12-07 | ryser.id kept out of silver until its sets are matched to 1001tracklists dates (`Date` stays null in bronze); silver's not-null and track-key rules unchanged. Within-site duplicates (one set under two platforms, e.g. ADE and Awakenings) are removed by the bronze reader. |
| 2026-12-14 | livetracklist dropped: anonymous visitors see only the first 10 tracks of a set (the rest needs Premium; sign-up isn't open), and its robots.txt blocks AI crawlers. The legacy script and `src/data_crawlers/` are deleted; reconsider only if access opens (stage 5). |
