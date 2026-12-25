# Data enrichment for the chat: artist profiles and vector search (plan, 2026-12-24)

Two offline features that give the chat's agents more to work with:

1. **Vector search**: the two skeleton tools in `src/chat/agent_tools.py`
   (`vector_search_artists`, `vector_search_only_djs`). Artist documents are embedded offline;
   in the Lambda only the visitor's query is embedded, and the similarity search runs in numpy
   over a matrix held in memory. No vector database.
2. **Artist and island profiles**: a short, grounded description of every artist (who they are
   in this graph, their usual genres, era, who they connect to) and every island. Built offline
   from our own data first, then from an LLM summary of it, and later from public text (artist
   bios, set write-ups) found through the links the scrapers already store.

They share one build: a profile is also the document that gets embedded, so better profiles
mean better vector search. Context: [graphRAG_llm_engineering.md](graphRAG_llm_engineering.md)
(agents and tools), [backend_deisgn.md](backend_deisgn.md) (medallion layers, cost principles),
[web_scraper_design.md](web_scraper_design.md) (bronze tables, site rules).

---

## 1. Goals and constraints

- **Offline build, files at runtime.** All the expensive work (LLM summaries, document
  embeddings) runs in the export step. The Lambda reads gold files from the private bucket, the
  same way it reads the sets file (`src/chat/sets.py`). This is cost principle 3 ("no database
  until a query needs one"), and the "Not used: OpenSearch / vector DB" row.
- **Same ids as the map.** Profiles and vectors are built in the same export run as the graph,
  from the graph file and the chat sets file, and record the `graphVersion` and `silverRunId`
  they were built from. Their artist ids are graph node ids by construction.
- **Grounded text only.** A profile says only what our data or a named source says. Each profile
  lists its sources. The LLM writes summaries from the facts it is given, not from what it
  remembers about the artist (decision 4).
- **Pay once for each input.** Summaries and embeddings are cached by a hash of their input, so
  rebuilding for a new graph only pays for artists whose facts changed.
- **Cost guard on every billed step.** Every step that calls a model gives an estimate first
  (`--dry-run` is the default) and stops above `--budget-usd`.
- **Tools never fail a turn.** Missing files, a model mismatch or a Bedrock error return a
  `note`, like the other tools do.
- **No change to the public graph contract.** Everything here is private chat gold. Showing
  island names on the map would be a separate contract change, done later (decision 7).

## 2. How it fits

```
silver run ─► export_web_graph ─► graph/v1/<graphVersion>.json           (exists)
          └─► export_chat_sets ─► gold/chat/sets.v1/<version>.json.gz    (exists)
                     │
                     ▼  src/export_chat_profiles.py (new; reads the two gold files above)
   1. fact cards     (deterministic; no LLM, no network)
   2. summaries      (LLM, cached by input hash)            ── stage 2
   3. embeddings     (Bedrock embedding model, cached)      ── vector search
   4. write gold     gold/chat/profiles.v1/…  gold/chat/vectors.v1/…  (pointers last)

later: bronze/enrichment/<source>/ ─► silver/artist_texts/ ─► input to step 2   ── stage 3
```

### Build order

Vector search is only as good as the documents behind it, and today the only descriptive data is
the scraped genre label (on about a third of tracks). So build in this order:

| Stage | What | LLM | Network | Gives the chat |
|---|---|---|---|---|
| **1. Fact cards** | Per artist and per island: sets, years, platforms, genres, top connections, labels | no | no | `get_profile` with facts; a document for every artist |
| **1b. Genre coverage** | Carry the Discogs/Spotify genres already cached by `genre_download_script.py` onto tracks | no | no | Genres on far more tracks: better cards, better `genre_search` |
| **V. Vector search** | Embed the fact cards; search in the Lambda | no | Bedrock (one call per query) | The two vector tools work |
| **2. Summaries** | An LLM writes a tagline, summary and tags from each card; re-embed | yes (batch) | Anthropic API | Readable profiles; much better vector search |
| **3. Public text** (later) | Bios and set write-ups from public sources, fed into stage 2 | yes | source APIs | Who the artist actually is, beyond our data |

Each stage ships on its own and leaves the chat working.

---

## 3. Stage 1: fact cards

`src/enrichment/facts.py`: pure functions over the graph payload (`src/graph_contract.load_graph`)
and the chat sets (`SetLists.from_payload`), so tests use synthetic data and no files.

### Artist card

| Field | From | Notes |
|---|---|---|
| `id`, `label` | graph node | |
| `roles` | sets, edges | `dj` (has played a set), `artist` (tracks played by others), `remixer` |
| `sets` | `SetLists.sets_for_dj` | count, first and last date, platforms (Boiler Room, Mixmag Lab, HÖR, ...) |
| `topGenres` | track genres | as a DJ (genres of the tracks they played) and as an artist (genres of their tracks played by others), with each genre's share |
| `topPlayed` | `played` edges out | the 5 artists they played most |
| `topPlayedBy` | `played` edges in | the 5 DJs who played them most |
| `partners` | `b2b`, `collab` edges | |
| `signatureTracks` | tracklists | their 3 most-played tracks |
| `labels` | `Track.label` | top record labels of their tracks |
| `island`, `degree` | graph node | island key; degree and its rank |
| `bpm`, `key` | ryser.id / Brizm (later) | once silver carries BPM and key |
| `evidence` | computed | a 0–3 score of how much there is to say (sets, plays, genre coverage) |

A fixed template renders the card as text (`card_text`, about 80–150 words). That text is the
stage 1 embedding document and the input to stage 2. Template versions are recorded
(`cardTemplate: "c1"`), so a template change re-embeds everything.

### Island card

Island key and size; top 10 members by degree; top genres (plays of the members' tracks); the DJs
with the most sets; the span of years; platform mix; the 3 islands it links to most (edge counts
between islands). Islands are few (tens to low hundreds), so they are cheap to summarise.

### Stage 1b: genre coverage

`genre_download_script.py` has already searched Discogs and Spotify for each (artist, track) and
cached the answers (`discogs_search_cache.json`, `spotify_search_cache.json`,
`spotify_artist_genres_cache.json`), but the results never reach silver or the graph
(`graph_schema.md`, Genre enrichment; README known issue 14). Stage 1b reads those caches as
inputs and joins them to tracks by the same keys. It does not change the script or call the APIs
again (live-API code stays as it is).

Keep the three kinds of genre apart: `scraped` (the site's label, per track), `discogs` (per
release), `spotify` (per artist). Cards show which is which. The same join can later fill
`Track.genre` in the sets export, which clears the TODOs in `sets.py`, `agents.py` and
`genre_search`. Which genres count where is decision 10.

---

## 4. Feature 1: vector search

### What gets embedded

One document per artist: label + tagline + summary + tags (stage 2) + `card_text`. Before stage 2
it is just label + `card_text`.

- **Thin cards are skipped** (decision 2): an artist with no genre signal and fewer than 3 plays
  has nothing to match on, and a mass of near-identical documents adds noise. Exact search
  still finds them by name. The manifest records how many were embedded and how many skipped.
- **Neighbour names in the document** (decision 3): putting "often played with X, Y" in the text
  helps "artists like X" queries but makes X's name match many documents. Test both with the
  eval (section 9). The graph tools already answer "who is linked to X".

### Embedding model (decision 1)

**Recommended: Amazon Titan Text Embeddings V2 on Bedrock** (`amazon.titan-embed-text-v2:0`, 512
dimensions, `normalize: true`).

- The chat Lambda already calls Bedrock with its own role: no new vendor, no new secret, and the
  data stays in AWS in Europe. boto3 is in the Lambda runtime.
- Price is about $0.02 per million tokens (check the Bedrock pricing page): a full offline
  rebuild costs a few cents, and one query costs a millionth of a dollar.
- One call takes roughly 100–300 ms.
- First check it is offered in London:
  `aws bedrock list-foundation-models --region eu-west-2 --by-output-modality EMBEDDING --query "modelSummaries[].modelId"`.
  If not, call it in the nearest EU region that has it (a few tens of ms more) and scope the IAM
  ARN to that region.

| Option | At query time | Cost | Lambda bundle | Notes |
|---|---|---|---|---|
| **Titan V2 (Bedrock)**, recommended | 1 Bedrock call | ~free | nothing new | Same role and boundary as Haiku |
| Cohere Embed (Bedrock) | 1 Bedrock call | low | nothing new | Separate query and document modes, often better for retrieval; check region |
| Voyage AI | 1 HTTPS call | low | nothing new | Anthropic has no embedding model and points to Voyage; a new vendor and an API key in SSM |
| Static model in the Lambda (model2vec) | in process, ~1 ms | $0 | +30–60 MB | No network, weaker matches; the fallback if Bedrock latency or availability is a problem |
| Embed expected queries offline | nothing | $0 | small | Only covers phrasings we guessed; rejected |

Query and documents must be embedded by the same model with the same dimensions. The vectors
pointer records both, and the Lambda refuses to search on a mismatch (see below).

### Offline build (`src/enrichment/embed.py`)

- Render each document, hash it (`sha256(model + dims + text)`), look the hash up in the
  embedding cache, embed only the misses (Bedrock `InvokeModel`, a few parallel workers, retry on
  throttling).
- Cache: one file, `enrichment/cache/embeddings.<model>.<dims>.npz` in the private bucket
  (hash → vector), mirrored locally under `data/processed/enrichment/`. One file, not
  thousands of small objects.
- Output: rows L2-normalised, saved as **float16** (half the download), row order given by an
  ids file. About 10,600 artists × 512 dims × 2 bytes ≈ 11 MB, or less with thin cards skipped.

### In the Lambda (`src/chat/vectors.py`, new)

```python
class Embedder(Protocol):            # injected, so tests use a fake
    model: str
    dims: int
    def embed(self, text: str) -> np.ndarray: ...   # unit vector, float32

@dataclass(frozen=True)
class VectorIndex:
    version: str
    graph_version: str
    model: str
    dims: int
    ids: tuple[str, ...]
    matrix: np.ndarray               # float32 [N, dims], unit rows (upcast from float16 on load)
    is_dj: np.ndarray                # bool [N]

    def search(self, q: np.ndarray, k: int, only_djs: bool) -> list[tuple[str, float]]:
        scores = self.matrix @ q                      # cosine, since rows and q are unit vectors
        if only_djs:
            scores = np.where(self.is_dj, scores, -np.inf)
        top = np.argpartition(-scores, k)[:k]
        return sorted(((self.ids[i], float(scores[i])) for i in top), key=lambda t: -t[1])
```

- **Upcast to float32 on load.** numpy's float16 matrix product doesn't use BLAS and is slow;
  float32 costs about 22 MB of memory and searches 10k rows in a few milliseconds.
- **Loading:** a `VectorsLoader(storage)` like `SetListsLoader`: pointer, sha256 check, re-read
  at most every 15 minutes. It loads **on the first vector step**, not at cold start, because
  most turns never use it.
- **Query embedding:** `BedrockEmbedder` (boto3 `bedrock-runtime`, connect timeout 2 s, read
  timeout 5 s, 1 retry). A small LRU cache of query → vector, because the assessment step can
  ask again with the same text.
- **DJ filter:** `is_dj` is stored with the vectors at build time (the artist has a set in the
  sets file). `vector_search_only_djs` is the same search with the mask.
- **Version drift:** drop hits whose id isn't in the current graph (the graph can move before
  new chat gold lands). Log when `graph_version` differs from the loaded graph.
- **Threshold:** hits below `VECTOR_MIN_SCORE` are dropped; set it from the eval. Return the top
  `MAX_VECTOR_RESULTS = 8`.
- **When it can't search** (no vectors file, model or dims mismatch, Bedrock error or timeout):
  return `{"query", "matches": [], "note": "Vector search isn't available right now."}`, so the
  assessment step can fall back to `genre_search` or exact search.

### Tool contract

Same shape as `exact_artist_retrieval`, plus the tagline, so the answer agent treats both alike:

```json
{"query": "dark, heavy techno DJs",
 "matches": [{"id": "…", "label": "…", "score": 61, "community": 4, "degree": 212.0,
              "tagline": "…"}],
 "note": "…"}
```

`score` is the cosine similarity × 100, rounded. Only the triage `query` text is embedded, never
the whole conversation.

### Cheap extra: search by example

"Artists like X" can use X's own row as the query: no embedding call at all. A
`similar_artists(artist)` tool (resolve X, take its row, search, leave X out) is a few lines once
the index exists. Add it if the eval shows the triage agent asks for this a lot.

---

## 5. Feature 2: artist and island profiles (stage 2)

`src/enrichment/summarise.py`. An LLM turns each fact card (and, in stage 3, its source texts)
into a short profile.

### Output (structured output, a Pydantic model)

| Field | Limit | Use |
|---|---|---|
| `tagline` | ≤ 12 words | Shown in lists (search hits, neighbours, island members) |
| `summary` | ≤ 70 words | Who they are in this graph: style, era, platforms, who they connect to |
| `tags` | ≤ 8, lowercase | Genre and style words, preferring the genres that appear in the card |
| `confidence` | high / medium / low | How much evidence there was; low means "say little" |
| `sourcesUsed` | ids | Which input blocks were used (`facts`, `discogs`, `youtube:<set>`, ...) |

Islands get `name` (2–4 words, for example a genre and a scene), `tagline` and `summary`.

### Prompt rules

- Use only the facts and source texts given. No biography, nationality, labels or dates that
  are not in them (decision 4).
- No numbers in the summary: the facts carry the numbers, and the answer agent reads both.
- Thin evidence: one plain sentence, `confidence: low`.
- One fixed system prompt with two or three examples. It is the same for every request, so
  prompt caching applies, and it is versioned (`promptVersion: "p1"`) like the card template.

### Model, batching and cost

- **Artists: `claude-haiku-5-5`, effort `low`, through Message Batches** (50% off, results
  within 24 hours). Rough full rebuild, about 8,000 non-thin cards: ~1,100 input tokens each
  (system prompt + card) and ~350 output tokens (summary and some thinking). That is about
  8.8M input × $0.10/MTok + 2.8M output × $0.50/MTok ≈ $2.30, so **about $1.15 with the
  batch discount**. Anthropic API prices as of 2026-11 (Bedrock prices differ); recheck before
  running. Incremental runs only pay for changed cards: cents.
- **Islands: `claude-sonnet-5-5`.** Few requests and read often, so the stronger model is
  affordable (well under $1 a run).
- If a sample of Haiku profiles reads badly, try Sonnet 5.5 on the top ~1,000 artists by
  degree first (about 20× the price per token) before moving everyone to it.
- Batch or Bedrock (decision 5): the offline job runs on the laptop (later GitHub Actions) with
  the API key in `.env` that `src/chat/llm.py` already uses. Bedrock batch inference also works
  but needs S3 input and output and a service role.

### Cache, checks and review

- **Cache key** `sha256(promptVersion + model + card_text + source texts)`, stored in one file,
  `enrichment/cache/profiles.v1.jsonl.gz` (private bucket, mirrored locally). Only misses are
  sent.
- **Automatic checks** before a profile is accepted: length limits; tags lowercase and
  deduplicated; **no artist names that aren't in the card** (a capitalised phrase that matches
  a graph node label must appear in the card's names); not refused or cut off. A failed profile
  falls back to the template text and is logged, never published half-made.
- **Human review:** `--review 20` prints 20 random new profiles next to their cards before the
  gold file is written. Read them before the first publish and after every prompt change.

---

## 6. Stage 3 (later): public text sources

Public text turns "plays techno and electro on Boiler Room since 2014" into who the artist is.
It runs as its own small scrapers, writing bronze like the tracklist scrapers do, and the site
rules in `web_scraper_design.md` apply (robots.txt, terms, polite rates, no proxies or block
workarounds).

### Sources, by priority

| Source | Our key | Endpoint | Gives | Limits and terms |
|---|---|---|---|---|
| **Discogs artist** | Discogs artist id, from the releases already matched in `discogs_search_cache.json` (check the cache keeps release ids) | `GET api.discogs.com/artists/{id}`, or the monthly data dump (CC0) | Profile text, real name, aliases, groups, links | 60 requests/minute with a token; the dump avoids API calls entirely |
| **MusicBrainz** | Discogs URL, else name | `/ws/2/url?resource=<discogs url>&inc=artist-rels`, `/ws/2/artist?query=` | Person or group, country, start year, genres and tags, links (Wikidata, Bandcamp, SoundCloud, official site) | 1 request/s; requires an honest User-Agent with a contact; core data CC0. The hub for working out who is who |
| **Wikipedia** | Wikidata id from MusicBrainz | `en.wikipedia.org/api/rest_v1/page/summary/<title>` | Short bio | CC BY-SA: credit it if quoted. Only well-known artists have pages |
| **YouTube set descriptions** | `set_links` rows with `link_type = youtube` (`media_id`, bronze) | YouTube Data API v3 `videos.list?part=snippet&id=<up to 50 ids>` | Set write-ups: event, city, artist intro | 10,000 units/day free, 1 unit a call (~30 calls for every set). The API policies limit how long API data may be stored: check before keeping raw text |
| **ryser.id / Brizm** | already in bronze | none | BPM and key per track | Structured data, not text: goes into the fact cards (`bpm`, `key`) once silver carries it |
| 1001tracklists DJ pages | `dj_urls`, `artist_urls` (bronze) | DJ pages | Links to the artist's other profiles | Blocks automation and has an access limit; robots.txt doesn't list artist pages as allowed. Check first; low priority |
| SoundCloud | SoundCloud `media_id` | API | Track descriptions | Needs a registered app; low priority |

Out of scope: Resident Advisor (no public API; check terms first) and anything needing a login
workaround.

### Working out who is who

Name collisions are the main risk ("Joy", "Ben", collectives that share a name). Use evidence we
already hold before trusting a name match:

1. **Discogs vote:** for each artist, take their tracks that were played and were matched to a
   Discogs release; read each release's credited artists; the Discogs id whose name matches gets
   a vote. Accept with at least 2 votes and most of them agreeing.
2. **MusicBrainz:** look up by the Discogs URL (an exact link). Fall back to a name search only
   when it gives one strong hit.
3. Store `external_ids` with the `method` and a `confidence`. Text from a source is used only
   above a threshold, and every profile lists its sources with URLs.

### Layout

```
bronze/enrichment/<source>/run=<runId>/responses.jsonl.gz   raw responses, never edited
silver/artist_external_ids/run=<runId>/data.parquet         artist → source ids, method, confidence
silver/artist_texts/run=<runId>/data.parquet                artist or set → source, url, cleaned text, fetched_at, licence
```

Weekly runs fetch only new artists. Older ones are fetched again after about 6 months. YouTube
write-ups also allow **set summaries** later (a `summary` on each set in the sets gold file).

---

## 7. Gold files (private bucket, read by the chat Lambda)

Same pattern as `gold/chat/sets.v1/`: immutable versioned files, a pointer written last, a sha256
checked on load. The Lambda's role can already read `gold/chat/*`.

```
gold/chat/profiles.v1/latest.json          {"version", "key", "sha256", "graphVersion", "silverRunId"}
gold/chat/profiles.v1/<version>.json.gz    {"schemaVersion": 1, "graphVersion", "silverRunId",
                                            "cardTemplate", "promptVersion",
                                            "artists": {id: profile}, "islands": {key: profile}}
gold/chat/vectors.v1/latest.json           {"version", "key", "sha256", "idsKey", "idsSha256",
                                            "graphVersion", "model", "dims", "docTemplate", "count"}
gold/chat/vectors.v1/<version>.npy         float16 [count, dims], unit rows (np.save; load with allow_pickle=False)
gold/chat/vectors.v1/<version>.ids.json    {"ids": [...], "isDj": [...]}  (row order)
```

An artist profile:

```json
{"id": "…", "tagline": "…", "summary": "…", "tags": ["…"], "confidence": "medium",
 "facts": {"roles": ["dj", "artist"],
           "sets": {"count": 3, "first": "2014-05-02", "last": "2023-09-14", "platforms": ["Boiler Room"]},
           "topGenres": [{"genre": "…", "share": 0.4, "kind": "scraped"}],
           "topPlayed": ["…"], "topPlayedBy": ["…"], "partners": ["…"],
           "signatureTracks": [{"title": "…", "plays": 5}], "labels": ["…"]},
 "sources": [{"id": "facts"}, {"id": "discogs", "url": "…"}],
 "generated": {"model": "claude-haiku-5-5", "promptVersion": "p1"}}
```

Size: about 10,600 profiles at ~1.5 KB is ~16 MB raw, ~3–4 MB gzipped. Measure the Lambda's
memory once it is loaded (decision 9).

---

## 8. Chat changes

| File | Change |
|---|---|
| `src/chat/vectors.py` (new) | `Embedder`, `BedrockEmbedder`, `VectorIndex`, `VectorsLoader` |
| `src/chat/profiles.py` (new) | `Profiles`, `ProfilesLoader` (copy of the `sets.py` pattern) |
| `src/chat/agent_tools.py` | Implement both vector tools; new `get_profile(artist)`; add `tagline` to `exact_artist_retrieval` matches, `get_neighbours` entries and `get_island` members; island profile in `get_island`; island names in `graph_overview` |
| `src/chat/agents.py` | `GetProfile` step; drop "(not built yet)"; tell triage when to use vector search (descriptive questions with no names: "dark heavy techno DJs", "who plays jungle and footwork") and when to use exact search (a name is given) |
| `core.py`, `harness.py`, `app.py`, `dummy_core.py` | Pass profiles and vectors to the core. Suggest one `ChatData(graph, sets, profiles, vectors)` bundle so the `answer` signature stops growing (decision 6; a multi-file change) |
| `pyproject.toml` | Add `numpy` to the `chat` group; `build_chat_lambda.py` then packages it (arm64 wheel, ~20 MB unpacked, well inside the limit) |

Token budget: lists carry only `tagline`; the full profile comes from `get_profile`, or with the
top hit of `exact_artist_retrieval`. Profile sources are for grounding: answers can't link to
outside URLs today (`links.py` allows graph links only, contract 6.3), and changing that is a
contract change (decision 8).

---

## 9. Infra, testing and evaluation

### Infra

- `infra/chat/lambda.tf`: a statement allowing `bedrock:InvokeModel` on
  `arn:aws:bedrock:<region>::foundation-model/amazon.titan-embed-text-v2:0`, next to
  `InvokeHaiku`.
- The permissions boundary in `infra/account/github_chat_deployer.tf` must allow it too. That is
  the shared account stack: plan it only from a branch with main merged.
- Check Bedrock model access for Titan V2 in the region.
- The offline build needs `bedrock:InvokeModel` too: the local profile now, the publisher role
  once it runs in GitHub Actions.
- Lambda memory: 512 MB today. Watch it with profiles and vectors loaded. 1024 MB also gives
  more CPU for loading.

### Cost

| Item | When | Estimate |
|---|---|---|
| Fact cards | every export | $0 |
| Document embeddings | full rebuild (~2.5M tokens) | ~$0.05 |
| Query embedding | each vector step (~30 tokens) | ~$0.000001 |
| Artist summaries (Haiku 5.5, batch) | full rebuild | ~$1–3; incremental runs cents |
| Island summaries (Sonnet 5.5) | when islands change | < $1 |
| Stage 3 source APIs | weekly | $0 (free tiers) |
| Lambda | +0.2–0.4 s on a cold start (numpy, files); +~150–300 ms per vector step | ~$0 |
| S3 | a few MB per version | ~$0 |

### Tests (synthetic data only, like the other chat tests)

- `tests/test_enrichment_facts.py`: cards from a tiny graph and sets payload; thin-card rule;
  template output stable.
- `tests/test_chat_vectors.py`: ranking with a fake embedder and fixed vectors; DJ mask;
  threshold; ids not in the graph dropped; notes for a missing file, model mismatch and embedder
  error.
- `tests/test_chat_profiles.py`: loader, sha256 check, schema version.
- `tests/test_enrichment_summarise.py`: fake client; cache hits skip the call; the checks reject
  an invented name; budget guard stops before submitting.

### Evaluation

- **Vector search:** a hand-written set of about 30 descriptive questions with the artists that
  should come back (`src/enrichment/eval/vector_queries.yaml`; written by someone who knows the
  scene). `uv run python -m src.enrichment.eval_vectors` reports recall@8 and MRR. Run it for:
  fact cards only vs with summaries; 256 / 512 / 1024 dims; neighbour names in or out; and to
  set `VECTOR_MIN_SCORE`. It costs almost nothing (30 Titan calls).
- **Profiles:** the `--review` sample, plus a count of profiles the checks rejected per run.

---

## 10. Implementation steps

Each step is one reviewable change and leaves the chat working.

1. **Fact cards**: `src/enrichment/facts.py` and tests; a local preview command writing
   `data/processed/enrichment/cards.jsonl`.
2. **Genre coverage (1b)**: join the cached Discogs/Spotify results onto tracks (inputs only;
   `genre_download_script.py` unchanged). Optionally feed the same join into `export_chat_sets`.
3. **Embeddings and gold writer**: `src/enrichment/embed.py` and `src/export_chat_profiles.py`
   (cards → vectors → gold files, pointers last, `--dry-run` default).
4. **Lambda vector search**: `src/chat/vectors.py`, both tools, numpy in the `chat` group, IAM
   and boundary, tests. Upload by hand, like the sets file (`pipeline_map.md` section F).
5. **Eval baseline**: the question set and first numbers.
6. **Summaries**: `src/enrichment/summarise.py` (batch, cache, checks, budget), island profiles,
   `src/chat/profiles.py`, `get_profile` and taglines in tools; re-embed; re-run the eval.
7. **Publishing**: build and upload chat gold in the same run as the graph publish (today it
   is uploaded by hand; that wiring is already a TODO in `pipeline_map.md` stage 7).
8. **Stage 3**: Discogs and MusicBrainz identities first, then Wikipedia, then YouTube write-ups.

When built, update `pipeline_map.md` (stage 7 and the runbook), the medallion table and storage
list in `backend_deisgn.md`, step 0 in `graphRAG_llm_engineering.md`, and `src/chat/chat_readme.md`.

---

## 11. Open decisions

| # | Decision | Recommendation |
|---|---|---|
| 1 | Embedding model | Titan Text Embeddings V2, 512 dims, if offered in eu-west-2 (check first) |
| 2 | Embed thin cards? | No: skip them; exact search still finds them |
| 3 | Neighbour names in the embedding document? | Decide by the eval |
| 4 | Let the LLM add what it knows about an artist? | No: grounded only. Real bios come from stage 3 sources, with provenance |
| 5 | Summaries through the Anthropic Batches API or Bedrock batch inference | Anthropic Batches (simplest, key already in `.env`), unless all spend must be on AWS |
| 6 | Bundle the core's inputs into `ChatData` | Yes, in the vector search change (touches core, harness, app, dummy core and tests) |
| 7 | Island names on the map | Later; it is a front end ↔ back end contract change |
| 8 | Link to profile sources in answers | Later; needs contract 6.3 to allow outside links |
| 9 | Lambda memory | Measure with everything loaded; 512 → 1024 MB if needed |
| 10 | Which genres count in `genre_search` and cards (scraped vs Discogs vs Spotify) | Keep them apart and labelled; let `genre_search` say which kinds it counted |
| 11 | YouTube API storage policy for raw descriptions | Check before stage 3 YouTube work; keep only derived summaries if raw text can't be stored |
