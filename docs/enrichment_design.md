# Enrichment design: genre metadata

Status: plan (2026-12-26). Step 0 probe passed (results below).

## Goal
Collect the genre tags every source gives for each artist and track, as **metadata**, and
attach them as context for the Selector (the chat assistant). No source is trusted to be right:
Spotify tags artists, not tracks, with micro-genres ("stutter house"); Discogs tags releases;
1001tracklists has one genre per track that users enter, for 40% of tracks. So nothing here
picks a winner or a "true" genre. Each tag keeps its source and level, and the reader (the
Selector, or a person) weighs them.

Out of scope: a canonical genre per node, genre colours or filters in the graph, and grouping
micro-genres into families. Those can be built downstream from the same table.

## Sources

| Source | Level | Tag | Status |
|---|---|---|---|
| 1001tracklists | set | `sets_table.genres` (the set page's tags, `\|`-joined) | in silver (`frontend-stages-1-2`); no new requests |
| 1001tracklists | track | `genre_raw` (one value) | already in bronze; no new requests |
| Spotify | artist | `genres` (0–n micro-genres) | phase 1; probe passed |
| Discogs | release (the track's) | `genre` + `style` lists | phase 2; probe: 7/8 tracks found, 60 req/min |
| Deezer, MusicBrainz | album / recording | | dropped: probe found few hits or no tags |

Brizm and ryser.id give no genre.

## Step 0 probe results (2026-12-26, `uv run python -m src.enrichment.probe spotify`)
Client credentials only. Search: hits for 8/8 probe tracks, ISRC on every top hit.
`GET /artists?ids=` (bulk): genres for 7/8 artists (Peggy Gou: none), e.g. Caribou `idm`;
DJ Rashad `footwork, chicago house, miami bass, baltimore club, g-house`.
`/audio-features`: 403 (not needed).

## Pipeline position
```
scrape (bronze) ─► clean (silver) ─► genre sources (bronze/api) ─► genre_tags ─► chat context
                                                                           └─► export / analytics (later)
```
Input is the latest silver run (the cleaned, merged names that become graph nodes). Every
source writes its raw answers to bronze; one derived table gathers the tags from all of them.

## Outputs: genres on the three silver tables
Genres come at three levels (set, track, artist), and every level is joined onto all three
tables. A table gets the tags at its own level as they are, and tags from other levels counted.

| Table | Key | Own level | Counted from the other levels |
|---|---|---|---|
| `cleaned_br_data` (tracks) | row (`set_id` + `Number`) | `genre_1001` (the row's `Genre`), `genres_discogs` | `set_genres_1001`: its set's tags; `artist_genres_spotify`: the union over `Artist0..n` |
| `sets_table` | `set_id` | `genres` (already there) | `track_genre_counts_<source>`: tags over the set's tracks; `artist_genre_counts_spotify`: over the artists played |
| `artist_table` (new) | `artist` (cleaned name = graph node id) | `genres_spotify`, `spotify_artist_id` | `track_genre_counts_<source>`, `set_genre_counts_1001` for the tracks they made, and the same for the sets they played (as DJ) |

Counts are `{tag: n}` maps (stored as `list<struct<tag, n>>` in parquet), so a reader can see
"techno 12, ambient 4" and how much evidence there is. Lists keep the source order. Nothing is
merged across sources.

The clean job's tables are not changed. `src/enrichment/genre_tables.py` (**built**,
`tests/test_genre_tables.py`) writes three silver tables, each its own run, whose manifest
`inputs` name the track and sets runs used:
`silver/cleaned_br_data_genres/`, `silver/sets_table_genres/`, `silver/artist_table/`.
Run: `uv run python -m src.enrichment.genre_tables [--dry-run] [--tracks-run ID] [--sets-run ID]`
(stops if the sets run holds sets the track run lacks).

Built columns (2026-12-26): tracks `genre_1001`, `set_genres_1001`, `artist_genres_spotify`;
sets `track_genre_counts_1001`, `artist_genre_counts_spotify`, `dj_genres_spotify`; artists as
below. Discogs columns join the same way when phase 2 lands. On local bronze (35 sets) the
tables come out at 876 tracks, 35 sets and 750 artists (= the graph's nodes).

### `artist_table` (silver, one row per artist)
Every name in `Artist0..n`, `RemixOrEdit0..n` and `DJ0..n` of the track run:

| Column | Notes |
|---|---|
| `artist` | cleaned name, the graph's node id |
| `roles` | `artist`, `remixer`, `dj` (any of them) |
| `track_count`, `play_count` | distinct tracks credited, plays of them |
| `set_count`, `first_set_date`, `last_set_date` | as DJ |
| `spotify_artist_id`, `spotify_name`, `spotify_match_method` | null when not matched |
| `genres_spotify` | list; empty when no genres or no match |
| `track_genre_counts_1001`, `track_genre_counts_discogs` | over plays of the tracks they made or remixed |
| `track_set_genre_counts_1001` | the tags of the sets those plays were in |
| `played_genre_counts_1001`, `played_genre_counts_discogs` | over the tracks they played as DJ |
| `set_genre_counts_1001` | over the sets they played |

## Tag store: `data/processed/enrichment/genre_tags.parquet`
The joins above are built from one long table, one row per tag:

| Column | Type | Notes |
|---|---|---|
| `entity_type` | string | `artist` or `track` |
| `entity` | string | cleaned artist name (graph node id), or a track key (`Artist - TrackName`) |
| `source` | string | `1001tracklists`, `spotify`, `discogs` |
| `source_level` | string | `artist`, `track`, `release` |
| `tag` | string | as the source gives it, lower-cased and trimmed; no mapping |
| `tag_kind` | string | `genre` or `style` (Discogs has both; the others `genre`) |
| `source_id` | string, null | Spotify artist ID, Discogs release ID, 1001tracklists track ID |
| `match_method` | string | `exact` (1001tracklists' own row), `track_search`, `name_search` |
| `fetched_at` | timestamp | |

Entities a source could not match get no rows here, and are recorded in a separate
`genre_lookups.parquet` (`entity, source, status, fetched_at`) so retries can be scheduled.

### Rolled up for the Selector
`src/enrichment/genre_context.py` builds, for each artist, a short summary from the tags of the
artist and the tracks they played or made, with counts by source, e.g.:

```
Spotify (artist): idm, electronica
Discogs styles on their tracks: techno (12), ambient (4), idm (3)
1001tracklists on their tracks: techno (20), house (3)
```

How it reaches the chat (a graph contract field, or a side file the chat Lambda loads) is
decided with the chat work. Proposed: a side file published with the same `graphVersion`, as
the backend doc already suggests for extra chat data, so the graph payload stays small.

## Phase 1: 1001tracklists + Spotify
1. **1001tracklists tags.** Read `genre_raw` from bronze, join it to silver tracks by
   `set_id` and position, and write it as `track` rows. No requests.
2. **Spotify candidates.** Unique artists, remixers and DJs from silver, with up to 3 of their
   tracks, most played first. Who is looked up (`plan_lookups`), in this order:
   - **new**: never looked up: searched;
   - **retry**: no match / ambiguous / "never" override older than 30 days ± 5: searched;
   - **refresh**: matched older than 90 days ± 15: the saved ID only, through
     `GET /artists?ids=` (50 per request, no search); searched again only if Spotify no longer
     knows the ID.
   The ± is a fixed offset per artist (a hash of the name), so a day's answers go stale over a
   month, not all at once. Name-only matches the name rule now rejects count as new.
3. **Resolve the artist ID** through a track search (`track:"T" artist:"A"`), taking the ID of
   the matching artist in the result, not the first one listed. Fallback: `type=artist` search,
   accepted only on an exact normalised name match. Overrides in
   `src/resources/spotify_artist_overrides.csv` (`artist, spotify_artist_id`; empty = never)
   win over search.
4. **Fetch genres** with `GET /artists?ids=`, 50 at a time.
5. **Write** raw answers to `data/raw/bronze/api/source=spotify/run=<runId>/` (responses
   `jsonl.gz` + manifest), rebuild `genre_tags`, print a report: match rate per method, share
   with genres, top 20 tags.

About 8.5k searches + ~170 bulk calls on the first run, ~75 minutes at 2 requests/second, no
cost. `--limit 200` first to check match quality.

## Phase 2: Discogs (**built**: `src/enrichment/discogs.py`, `tests/test_enrichment_discogs.py`)
Per unique track (`Artist - TrackName` in silver; 23,574 on run `20261226T142320Z`), one
`/database/search` with `artist` = first credited artist, `track` = title, `type=release`. A
result counts when the release's artist (its title before ` - `, Discogs' `(2)` numbering
ignored) is one of the track's credited artists or remixers (`release_artist`); else the first
"Various" release (`compilation`). The search result carries `genre`, `style` and `year`, so
no release is fetched: one request per track, ~1/s (Discogs: 60/minute), ~7 hours first run.

Who: new tracks (most played first), then no-match older than 60 ± 10 days, then matches older
than 365 ± 61 days. Bronze: `bronze/api/source=discogs/`, parts of 100 tracks. CLI:
`uv run python -m src.enrichment.discogs [--limit N] [--max-minutes M] [--dry-run]`.
Joined by `genre_tables` as `genres_discogs` / `styles_discogs` (tracks),
`track_{genre,style}_counts_discogs` (sets, artists) and `played_{genre,style}_counts_discogs`
(artists, as DJ). Discogs' genre is nearly always "Electronic": the styles carry the detail.

Not done: reusing the legacy `discogs_search_cache.json` (its keys are legacy names, and it
holds genres only), checking a match against the release's tracklist (one more request).

## Code
- `src/enrichment/spotify.py` (**built**, `tests/test_enrichment_spotify.py`): candidates,
  matching, a paced client (`429`/`Retry-After`, `401` token refresh, `5xx` backoff) and
  bronze parts of 200 artists; CLI `uv run python -m src.enrichment.spotify [--limit N]
  [--dry-run] [--silver-run ID]`. Its client moves to a shared `http.py` when Discogs comes.
- `src/enrichment/genre_tags.py`: rebuilds `genre_tags` and `genre_lookups` from bronze
  (1001tracklists + every API source).
- `src/enrichment/genre_tables.py`: builds `artist_table` and the genre joins onto
  `cleaned_br_data` and `sets_table` from `genre_tags`, as silver runs.
- `src/enrichment/genre_context.py`: the per-artist summary for the Selector.
- No spotipy (its user-login flow is not needed and does not work in a Lambda). The legacy
  `src/genre_download_script.py` and `src/main.py` are not changed.

## Tests
`tests/test_enrichment_spotify.py`, `tests/test_genre_tags.py`; fixtures, no live calls.
Matching (accents, `&`/`and`, feat., remixes, wrong-artist rejection), ID taken from the right
artist in a multi-artist result, refresh and override rules, `429` handling, the table rebuild
keeping the newest answer per entity and source, and the summary format.

## Done when
Phase 1 run complete, 50 random Spotify matches checked by hand (wrong ones fixed in
overrides), the summary reviewed for a handful of well-known artists, tests and ruff pass.

## Later
- The chat delivery (above) and, if wanted, genres on graph nodes (graph contract change:
  export, `contract.ts` and both docs together).
- 1001tracklists player links → Spotify track IDs, for exact matching instead of search.
- Beatport track genres via store links (Brizm has them), if API access can be had.
- Spotify's Developer Terms on storing and showing its data, before tags are published.

## Automation (build-silver)
`.github/workflows/build-silver.yml` runs the enrichment after the track and sets tables:
download `s3://<private>/bronze/api/source={spotify,discogs}/` → `src.enrichment.spotify` and
`src.enrichment.discogs` side by side, each `--max-minutes 25` (new and stale only; the rest is
due next build) → `src.enrichment.genre_tables` → log in to AWS again (sessions last an hour) →
upload both sources' parts (manifests last) → upload silver as before. The enrichment steps are
`continue-on-error`: they never block the silver upload. Needs the secrets `SPOTIFY_CLIENT_ID`,
`SPOTIFY_CLIENT_SECRET`, `DISCOGS_USER_TOKEN` and the `ReadWriteEnrichmentLookups` statement on
`boiler-room-silver-builder` (`infra/pipeline/github_silver_builder.tf`). A build gets through
~1,400 Discogs tracks and ~1,600 new Spotify artists; run the first full lookups locally and
upload them once, per source:
`aws s3 sync data/raw/bronze/api/source=<source>/ "s3://$bucket/bronze/api/source=<source>/"`
(parts first, then `--exclude "*" --include "*manifest.json"`).

## Chat gold: `gold/chat/tables.v1/` (**built**: `src/export_chat_tables.py`)
Three tables from the genre silver, for the chat Lambda, each source's tags kept apart:

| Table | One row per | Genres |
|---|---|---|
| `artists` | artist, remixer, DJ | `spotify` (their own); `own_*` (their tracks as others played them: 1001, Discogs genres/styles); `played_*` and `sets_1001` (what they played as a DJ) |
| `sets` | set, newest first | `1001_set` (the page's tags); track counts for 1001, Discogs genres/styles and the artists' Spotify genres; `spotify_djs` |
| `tracklists` | set: its tracks in order | per track `1001`, `discogs_genres`, `discogs_styles` (Spotify via the artists table) |

- One `latest.json` (written last) names all three, so the chat never mixes versions. The
  export refuses genre runs built from different track runs.
- build-silver runs it after the silver upload (`continue-on-error`); the role may write only
  `gold/chat/tables.v1/*`. It follows the newest silver, so it can be ahead of the map until
  publish-graph runs (accepted: one button).
- The chat (`src/chat/sets.py`) loads all three (about 2.5 MB gzipped, ~1 s); it falls back to
  `gold/chat/sets.v1/` until the tables exist. Tools: `genre_search` (per source, `source`
  filter, `artists_tagged`, `top_sets`, coverage), `get_artist` (new), `get_sets` (set genres).

## Dependencies
- `sets_table` (`src/silver_sets.py`) is on `main` since 2026-12-26.
- The latest local silver run (2026-11-29) is legacy data with no `set_id` and no sets run.
  The joins need track + sets runs built from the S3 bronze:
  `uv run python -m src.refresh_web_graph --raw-source bronze --s3 <bucket> --write-silver
  --silver-only`. Local bronze (35 sets) fails `row_count_drop` against the legacy run on purpose.
- Spotify lookups should run on that bronze-built silver, so names match the graph.

## Open questions
1. Track key: `Artist - TrackName` from silver, or the bronze `set_id` + position (exact, but
   one row per play rather than per track)?
2. Should the Selector see where each tag came from (proposed), or only a merged list?
