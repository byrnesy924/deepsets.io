# Boiler-Room-Analytics
Major TODO: Rename to deepsets, The map is the Set Map, and the AI is The Selector.

This repository contains a Community Analysis of the music played in Boiler Room DJ sets over time. In the future, I intent to mine out the genre of each community with NLP techniques.

Click on the graphic below to check out and interact the network of artists
<table style="width:100%;">
  <tr valign="top">
    <td align="center"><a href="https://hub.graphistry.com/graph/graph.html?dataset=a9604b01b4a84a0a82d1dba61fccb4d0&type=arrow&viztoken=c6c33a2d-984b-486b-955b-19e2ca78510b&usertag=4a751847-pygraphistry-0.34.17&splashAfter=1736163734&info=False&menu=False&showArrows=False&pointSize=0.7&edgeCurvature=0.0&edgeOpacity=0.5&pointOpacity=0.9" target="_blank"><img src="Images/br_analytics_screenshot.png" title="Click to open"></a>
    <a href="https://hub.graphistry.com/graph/graph.html?dataset=dc93907254204c92a86b67fa958ee0c8" target="_blank">Demo: Interactive visualisation of Boiler Room tracklists</a> 
    </td>
  </tr>
</table>

# Tech Stack
W.I.P as of 2026-11-20. Below is yet to be determined. In general, the goal is to do as much heavy lifting as possible offline and with the backend.

**Front End and Graph Rendering** (in [web/](web/); plan in [docs/front_end_design.md](docs/front_end_design.md))
- Vite + React + TypeScript for front end build w/ Tailwind CSS
- Graphology + Sigma.js for rending graph
  - Alternative to use cosmos.gl if the graph grows in size

**Back end cloud infrastructure**
- S3, Lambda functions, AWS Glue or ECS Fargate
  - As of 2026-11-20 this is all happening locally during development

**GraphRAG Backend**
- Lambda functions with DuckPGQ / DuckDB
  - Potential to upgrade to Postgres backend
  - Potential to upgrade to Neo4J for Graph QL; or Amazong Neptune; These are expensive alternatives
- Amazon Bedrock; alterinative is open router or digital ocean route
  - Opensearch is expensive --> may need to find an alternative for the RAG component

## Findings and Analysis
TODO

## Data Source
I scraped tracklist data from 1001 Tracklists - see the [code structure](#code-structure) below. 1001 Tracklists contains tracklist data from shows and DJ sets maintained by fans and listeners, and for sets played at Boiler Rooms goes back to 2010. Their website also uses a number of APIs (e.g. beatport) for track information. Given it is community maintained, data quality is *very patchy*, e.g., genres are often missing, Artists' spelling can change, and so on.

I also used Spotify's and Discogs' respective APIs to retrieve more genre data for the NLP part of the project. Three notes:
- Spotify currently only provides genres for **Artists** rather than individual songs. This made searching easier, but limits the precision of the following NLP analysis. Given the communities are clusters of artists, I am not bothered by this.
- Discogs does not seem to have poor precision on genres within dance music - often songs will only be tagged with "Electronic" (pending results of data collection, as of writing my internet is too bad where I am to actually perform this analysis) 
- Given the tracklist data quality is low in the first place, searching for for tracks and Artists (and especially remixes or edits) on the two platforms is made difficult, further limiting quality.

## Code structure
Given this was a relatively quick-and-dirty analysis mostly done for my interest and a bit of novelty, the code is not structured or written particularly elegantly.
I initially took a scripting approach, with the scripts operating in order. The scripts live in [src/](src/), and [src/main.py](src/main.py) wraps them and runs them together (see [Running Locally](#running-locally)). File paths are centralised in [src/utils/data_loading.py](src/utils/data_loading.py): raw inputs in `data/raw/` (read-only), derived outputs in `data/processed/`. Tests are in [tests/](tests/).

#### 1. Scrape Tracklist data from 1001 tracklist
The file [src/data_crawlers/scrape_live_1001tracklist_data.py](src/data_crawlers/scrape_live_1001tracklist_data.py) extracts the data from 1001 Tracklists.
To do so, I found an index page for Boiler Room sets on 1001 Tracklist. The function `get_urls_for_boiler_rooms` extacts each of these sets and their URL. The object `OneThousandOneTrackListPage` and its methods contain the behaviour for extracting the traclist.

#### 2. Clean Data and perform Fuzzy Mutching
The [clean data script](src/clean_br_data.py) performs a few functions:
- It performs some initial string cleaning and processing - repairing mojibake generically (UTF-8 read as cp1252, e.g. `FlÃ¼gel` → `Flügel`; a short hand list covers characters already lost to `?` when the pages were cached), and turning unknown placeholders (`ID`, `?`, `Unknown Artist`, `Unreleased`, blanks) and generic version words (`Original`, `Extended`, `Vocal`, ...) into nulls.
- Remixers are read only from parentheticals that end in a remix keyword (`Remix`, `Edit`, `Flip`, `Rework`, `VIP`, `Dub`, ...), with word boundaries, so subtitles like `(Into Your Hands)` and `Dubplate` no longer create remixer nodes. Featured artists (`Artist ft. X - Title`, `(feat. X)`) go to separate `Featured0..N` columns; they are silver-only for now and not used by the graph or the genre search.
- It also splits out all the artists/remixers/B2B DJs for a song (on `&`, `and`, `x`, `b2b`, `vs.`, `ft.`, `;`, ` + `, ` / `), except for names listed in [src/resources/no_split_names.txt](src/resources/no_split_names.txt). In the final analysis, the DJ, the Artist(s) and the Remixer(s) of each track played are connected by typed edges. Doing this also aids in string cleaning
- It then takes all the unique Artists (no matter what their envolvment) and merges in tiers. Names that differ only in case, accents or punctuation (`JAY-Z` / `Jay Z`) always merge. Every pair is also scored for string similarity; pairs above 92% between names of at least 8 characters are linked (the old 80% cutoff merged many different artists, e.g. `Billy Turner` / `Molly Turner`), and pairs above 65% are saved to `FuzzyMatching.csv` for review. Linked names are grouped into clusters, and each cluster is replaced by its most frequent spelling. Manual corrections go in [src/resources/artist_merge_overrides.json](src/resources/artist_merge_overrides.json) (`never` / `always` merge a pair)

I took the fuzzy matching approach to amend some of the data quality issues found in the 1001 tracklist data. Fuzzy matching is often not very precise (hence the name): setting the threshold too low will lead to completely different artists being merged together; setting it too high will limit the number of merges for artists that should be merged. In other words, you must trade off false-positives and false-negatives.
In this context, over-merging artists is a greater risk. This could lead to additional "bridge" connections between communities in the graph, or incorrect artists being placed into communities, which would make communitiy detection more difficult, less precise, and less accurate.
I performed a brief analysis of the number/proportion of artists caught by the 80% threshold and did some manual review of the artists merged to validate the results (see [this file](Images/histogram_of_similarity_values.png) and [this file below]())

[![Histogram of string similarity results for all combinations of artists](Images/histogram_of_similarity_values.png)](Images/histogram_of_similarity_values.png)
[![The tail of the histogram for detailed analysis](Images/tail_of_histogram.png)](Images/tail_of_histogram.png)

#### 3. Retrieve Genre data from Spotify and Discogs
Both of these services have APIs for searching for tracks and retrieving data on those results. Both also have python packages for retrieving this data, which I have used: [Spotipy](https://github.com/spotipy-dev/spotipy) and [Discogs client](https://github.com/joalla/discogs_client). The documentation for these projects was easy enough to use.
Note that as said above, the data quality is limited, both by the data quality upstream from 1001 Tracklists, and from these sources themselves.
The [genre script](src/genre_download_script.py) searches each unique (artist, track) pair once and saves results to JSON caches in `data/processed/`, so an interrupted run resumes where it stopped. It has unit tests with mocked clients but has not been run against the live APIs since these changes.

#### 4. Graph Aanlytics
The graph has one node per artist name and four typed, weighted edge types: `played` (DJ → artist/remixer), `remixed` (remixer → artist), `collab` and `b2b` (see [docs/graph_schema.md](docs/graph_schema.md)). I've used NetworkX for identifying the Louvain communities within the graph (weighted, seeded with `SEED` from [src/config.py](src/config.py)), and Graphistry for visualisation. In my experiences, graphistry can visualise large graphs better than most python specific graph analytics packages, although the aesthetic of Graphistry can be underwhelming. In the future, I want to attempt the viualisation again with Neo4J. 

## V1.0 Acceptance Criteria
- Web scraper module
  - Runs with AWS glue or lambda jobs etc.
  - LLM adjustment of artist names and songs / intelligent extraction
- Modern front end
- Live website
- Basic LLM chat feature live
  - Stretch goal: Full GraphRAG capability  

## TODO List
1. Create AWS Infrastructure to improve crawler and access to data
  - Add Mixmag crawler
  - Add Hoer crawler etc.
2. ~~Change front end to sleek, Django/website ready visualisation~~ Done: 1.0 of front end complete
3. ~~Greatly improve ability to graph / resources required~~ Done: Graph not rendered in browser but published by back end
4. Develop GraphRAG solution
5. ~~Change edges to contain meaning (artist played this persons song)~~ Done: edges are typed (`played`, `remixed`, `collab`, `b2b`) and weighted; see docs/graph_schema.md
6. Improve data principles: sets should have IDs, artists should have ID, etc.
7. Consider using a local LLM or Claude LLM calls to merge artists
8. Finish the genre search (the two known bugs — `None` ArtistIDs and non-400 Spotify errors — are fixed; still needs a live run, and genres still need to reach the graph: Known Issue 14)
9. Capture featured artists (`feat.` / `ft.`) as track metadata (e.g. a `FeaturedArtist` column per track) instead of treating them as remixers, and decide how they appear in the graph (Known Issue 16)
10. **Add a date filter to the front end** (show only sets within a date range). Needs back-end support: aggregated edges carry no dates, so the back end must either recompute weighted edges (and ideally layout/communities) for a requested range, or export per-period edge weights the front end can sum. See docs/front_end_design.md, stage 4.
11. ~~Recompute the web graph's communities from scratch every few months (back end, scheduled): `uv run python -m src.export_web_graph --fresh-communities`. Normal refreshes warm-start Leiden from the previous membership so the map stays stable, but warm-started communities slowly drift from what a fresh detection would find. See docs/backend_deisgn.md.~~ Done: Capability built
  - 11.a: Set up infra to run recompute and republish following scrapers
12. **Rebuild the front end for scale before the dataset grows** (front-end stage 5; do this when the new scrapers land, not before). The current front end downloads and draws the whole graph at once, which is fine at ~10k artists but not at the ~100k expected once more sources are scraped. Needed: load an overview first and fetch each community's detail as the user zooms in (tiered loading), a compact contract v2 (columnar/binary instead of JSON objects), a frame-rate check at 10x synthetic scale, and possibly a faster renderer (cosmos.gl). See docs/front_end_design.md, stage 5.

Items 13-19 come from a back end code review of `src/` (2026-11-30). Behaviour was checked with synthetic inputs or by reading the code; how often each affects the real data has not been measured.
14. **Fix data corruption in scraping, cleaning and the graph**
    - Open scraper cache files with an explicit UTF-8 encoding. The Windows default (cp1252) turns some characters into `?` (names that become all `?` are then discarded) and garbles UTF-8 files. Re-read or re-scrape affected pages.
    - Add word boundaries to the remix cleanup: `Dubfire` becomes `fire`, `The Editors` becomes `The ors`. `(Live)` and `(Joe's VIP)` also become remixers.
    - Stop truncating track names: everything up to the *last* `- ` is removed.
    - Review fuzzy merging: distinct names can score above 80 (e.g. `Mark Broom` / `Mark Bloom`), merges chain, and a `never` override only warns if the pair is still linked through a third name.
    - Count one track once per edge when the artist is also the remixer, or two spellings in a row merge into one name.
    - Fix name splitting: two spaces after `&` split `Echo &  The Bunnymen`, and `A, B` and `A vs B` are not split (for `feat.` see item 9).
    - Apply the mojibake fixes to `TrackName`, and therefore to remixer names.
15. **Make the scrapers reliable**
    - Handle non-200 responses and failed 429 retries instead of silently producing no tracks; cache successful retries; do not cache captcha pages.
    - Remove the `status_code = -1` override, which forces the old saved index so new sets are never found.
    - Stop sets with identical titles sharing one cache file (relates to item 6).
    - In the livetracklist scraper, tighten the URL regex (it matches any URL containing `room`) and check response status.
    - Tighten the row-count quality gate: only a drop of more than 50% blocks a run, so a large partial scrape failure can be published.
16. **Fix export and publishing**
    - Stop rounding drift changing `graphVersion` on unchanged data, which defeats the "identical data, skip publish" check ([src/web_layout.py](src/web_layout.py)).
    - Make `rollback` check that the file's internal version matches the one requested.
    - Validate the layout state properly before publishing (`[]` is currently accepted).
    - Before reporting "unchanged", check that the live graph file exists.
    - Catch bad keys, non-UTF-8 state and AWS errors, and retry a failed CDN invalidation (the pointer has already moved, and a rerun reports "unchanged").
    - Harden the graph validator ([src/graph_contract.py](src/graph_contract.py)): reject `NaN` coordinates, non-object edges, unknown edge types and negative weights, and never raise on malformed input.
    - Write the graph, layout state and manifest atomically.
17. **Fix pipeline behaviour**
    - Only call `plt.show()` when visualisation is wanted; it can block `refresh_web_graph`.
    - Move `logging.basicConfig` out of imported modules: `main.log` is never created and `Spotify_genre_data.log` is overwritten each run.
    - Save the genre-enriched table in `src/main.py`, which currently discards it (relates to item 8 and Known Issue 14).
18. **Minor fixes**
    - Run `git_revision` in the project root, not the current directory.
    - Make the silver content hash distinguish `1` from `"1"` in object columns.
    - Add an override for a legitimate large drop in rows, which currently blocks every silver write.
    - Handle an entirely empty `Artist` or `DJ` column so the quality checks can report it instead of cleaning crashing.
    - In the Spotify flow, catch connection errors and save the cache if the run crashes.
19. **Follow up on what the review did not cover**
    - Measure how much the items above affect the real data and cached pages.
    - Check Discogs matching against the live API: it compares a track name with a *release* title and relies on `artists_sort` (relates to item 8 and Known Issue 17).
    - Review `infra/` in full, and how the front end renders scraped names.

Old:
- When internet is better take a screenshot of graph for README
- Summarise findings and analysis, preferably after the genre data and NLP analysis
  - the aim is to mine out these communities and label them in a completely unsupervised manner
- Perform genre data extraction from Spotify and Discogs (internet where I am is so bad I cannot maintain a connection for long enough)
  - asses data quality, clean if necessary
- design and perform NLP analysis for communities
- intergate two analyses
- ~~Experiment with the Leiden algo for community detection rather than Louvain~~ Done for the web export (warm-started Leiden, `src/web_communities.py`); the Graphistry pipeline keeps Louvain
- Re-implement the graph visualisation with Neo4J

## Running Locally
You will need your own Graphistry account set up, with details saved in a .env. Similarly, for Discogs and Spotify's APIs, you will need to set up authorisation and save those in a .env.

The project uses [uv](https://docs.astral.sh/uv/). Clone the repository and run
```
uv sync
uv run python -m src.main
```
Individual stages can be run the same way, e.g. `uv run python -m src.clean_br_data` or `uv run python -m src.network_analytics`. Run the tests with `uv run pytest`.

## Known Issues
See [docs/graph_schema.md](docs/graph_schema.md) for how these affect the graph. Numbers are kept stable because tests and docs refer to them.

**Open**

- **14. Genre data never reaches the graph** (deferred): the aggregated edges carry no track details, and `network_analytics.py` reads the pre-enrichment parquet, so the Spotify/Discogs columns are unused.
- **16. Featured artists are recorded as remixers:** a track name like `Track (feat. X)` puts `feat. X` into `RemixOrEdit`, so the featured artist becomes a remixer node (with "feat." in the name) and gets `remixed` edges rather than `collab` edges. See TODO 9.
- **17. Genre script not verified against the live APIs:** the genre-retrieval fixes are covered by unit tests with mocked Spotify/Discogs clients only. In particular, Discogs matching reads `artists_sort` on each search result, which may trigger an extra request per result and be slow under the ~60 requests/minute limit.
- **18. Inter-community edges are not visually distinguished:** `IsInterCommunity` is computed, but the Graphistry encoding still colours edges by the source node's community.
- **19. Stale data dictionary counts:** the figures in [docs/data_dictionary.md](docs/data_dictionary.md) predate the cleaning fixes; re-run cleaning and refresh them.

**Fixed (2026-11-20)**

*Data cleaning ([src/clean_br_data.py](src/clean_br_data.py))*

1. **Empty-string hub node:** whole-cell `?`, `ID`/`Id`/`id` and blanks now become NaN, so they never form a node.
2. **Missing comma in the mojibake fix list:** `("Ã‚me" "Ame")` was a single string, so every `"Ã"` became `"‚"`. Fixed; the list is a tested constant.
3. **B2B split regex:** the escaped pipe meant `" and "` never split. Names now split on `&`, `and`, `x`, `b2b` (case-insensitive), with a do-not-split list for real names.
4. **Fuzzy merging was single-pass and non-transitive:** now clusters linked names (connected components) and uses the most frequent spelling, with `never`/`always` overrides.
5. **`clean_data` relied on a global `raw_df`** (and mutated its input): now works on a copy and snapshots the input itself.
15. **Generic remix words became remixer nodes:** leftovers like `Original`, `Extended`, `Radio`, `Club` in `RemixOrEdit` are now NaN (`GENERIC_REMIX_PATTERN`).

*Graph analytics ([src/network_analytics.py](src/network_analytics.py), [src/main.py](src/main.py))*

6. **Edge community was arbitrary for inter-community edges:** edges now get `CommunitySource`, `CommunityTarget` and `IsInterCommunity`; `LouvainCommunity` on an edge is always the source's.
7. **Louvain was unseeded:** now uses `SEED` from [src/config.py](src/config.py).
8. **Graph was undirected and unweighted:** edges are now typed (`played`, `remixed`, `collab`, `b2b`), directed where meaningful, and weighted by play count.
9. **`create_edglist` return annotation:** now `-> tuple[pd.DataFrame, pd.DataFrame]`.

*Genre retrieval ([src/genre_download_script.py](src/genre_download_script.py))*

10. **Match thresholds were effectively disabled:** now a single `MATCH_THRESHOLD = 60` on the 0–100 scale.
11. **`ArtistIDs` could be `None`:** handled; genres are fetched in batches and cached per artist.
12. **Non-400 `SpotifyException` left `test_search` unbound:** now logged and returns `None`.
13. **`DiscogsTrackID` was misnamed:** renamed `DiscogsGenres`.

### Skills
- AWS and Cloud Architecture, security, IAM
- Terraform, IaC

## License
Copyright (C) 2024-2026 byrnesy924

The code in this repository is licensed under the [GNU Affero General Public License v3.0 only](LICENSE) (AGPL-3.0-only), without any warranty. If you run a modified version as a network service, the license requires you to offer its users the corresponding source. Versions previously published under the MIT License remain available under those terms.

**Data is not covered.** Tracklist data originates from [1001 Tracklists](https://www.1001tracklists.com/), and genre data from Spotify and Discogs. This license grants no rights over that third-party data, including data derived from it.