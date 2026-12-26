# Front end design and implementation plan

Living document. The plan is delivered over several sessions. Update the **Status** column and the
[Decision log](#decision-log) as stages land.

## Goals
The front end needs to be:
- Sleek, modern and minimalist in look.
- Able to render a complex graph.
    - Rough upper estimate: about 200k edges and 20k nodes.
    - It can render parts at a time (major nodes first, smaller nodes loaded on zoom).
- Equipped with an LLM chat feature that uses a GraphRAG architecture.
    - Graph traversal needs to be fairly fast, but this may be a back-end-only feature.
- A bonus: smooth graph traversal from the front end.

## Architecture

```
 offline (Python, SEED=42)                     browser (static SPA)
 ─────────────────────────                     ────────────────────────────────────────
 cleaned_boiler_room_data.parquet              GraphSource  ──► validate (valibot)
   └─ network_analytics builders                    │              │
        └─ layout + communities                     │              ▼
             └─ graph.v1.json  ───── fetch ─────────┘        graphology Graph (not reactive)
                (contract below)                                   │
                                                                   ▼
 later: S3/CloudFront or back-end API                     Sigma.js (WebGL) canvas
        serving the same contract                         + React UI (panels, search, chat)
```

**Core rule:** the browser never reads the raw track table and never re-implements edge semantics.
Python turns the parquet into a **versioned graph contract** (nodes with positions and
communities, typed and weighted edges). The front end consumes only that contract, through a
`GraphSource` interface. When the back end arrives, it serves the same contract (or a paginated
version of it), and only the `GraphSource` implementation changes.

> **Why not read the parquet in the browser?** Doing so would mean shipping the 14k-row table,
> rebuilding `played`/`remixed`/`collab`/`b2b` edges in TypeScript (a second copy of
> `src/network_analytics.py` that would drift from it), and running layout and Louvain in the
> browser on every visit. Pre-computing in Python is faster to first render, deterministic
> (`SEED=42`), and matches how the future back end will work. "Load the parquet for now" means
> the parquet is the **source** of the exported file.

## Tech stack (defaults; confirm in stage 1)

| Area | Choice | Why / when to switch |
|---|---|---|
| Build | Vite + TypeScript `strict`, static SPA | SEO/SSR is not needed |
| UI | React 19 | Most widely supported and well documented. Switch to Svelte 5 or Preact if the runtime size becomes a concern |
| Graph | graphology + Sigma.js v3 (WebGL), used directly (no wrapper library) | Move to cosmos.gl if we pass ~50k nodes / 500k edges or panning drops below 30 fps |
| Styling | Tailwind CSS v4 (`@tailwindcss/vite`) with design tokens as CSS custom properties | |
| Validation | valibot (small, tree-shakeable) | zod if we need its ecosystem |
| Tests | Vitest (unit), Playwright + axe (a few end-to-end tests, from stage 2) | |
| Lint/format | ESLint (typescript-eslint) + Prettier | |
| Package manager | npm (ships with Node), Node 24 LTS pinned in `.nvmrc` | pnpm caused setup issues on this machine |
| Hosting (later) | S3 + CloudFront, matching the AWS back end | Cloudflare Pages for the least setup |

## Stages

| # | Stage | Outcome | Status |
|---|---|---|---|
| 1 | Foundation | Python export → contract file; `web/` scaffold; whole graph renders with pan/zoom | Done 2026-11-21 (real data: 10,330 nodes, 21,341 edges) |
| 2 | Core interaction | Search-to-focus, click to select, neighbour highlight, details panel, URL `?node=`, accessible node list | Done 2026-11-21 |
| 3 | Visual design | Tokens, light/dark theme, colour-blind-safe community palette, level-of-detail labels/edges, edge-type styling, loading skeleton | Done 2026-11-22 (leftovers in 3.5; palette beyond top 10 skipped) |
| 4 | Filters and exploration | Filter by edge type / community / weight / date range (needs back-end support: see README TODO 10); community overview; "path between two artists" | Done 2026-11-22, except the date filter (README TODO 10) |
| 5 | Scale | Tiered loading (overview of top nodes + per-community chunks on zoom), compact columnar/binary contract v2, perf overlay, cosmos.gl spike if needed | Deferred until the new scrapers grow the data (README TODO 12) |
| 6 | Chat UI (mocked) | Chat panel to contract part 6: streaming state machine, Markdown answers with clickable `node:`/`island:`/`path:` links, "Show on map" chips (the map moves only on click), thumbs up / down, debug tool panel; recorded mock streams | Done 2026-11-25 (mocked; see 6 below) |
| 7 | Back-end integration | `ApiGraphSource`; chat against the real endpoint (built by the project owner to contract part 6.6) | |
| 8 | Hosting and CI | Cloudflare Worker + R2 (planned as S3 + CloudFront; switched 2026-12-02), CSP/security headers, cache policy, CI gates (typecheck, lint, test, build, bundle budget, axe) | Done 2026-12-04: live at https://map.deepsets.io, deployed by CI on merge to `main` (see 8 below) |
| 10 | Artist sets | An artist's sets first in the details panel: "Sets they have played" and "Sets they appear in", each with date, title, event, duration, YouTube and 1001tracklists links | Built 2026-12-26 (contract part 5, "Artist sets") |
| 9 | Edge songs | Click an edge to see the plays behind it (date, DJ, artist – track); hover highlight on edges; per-step song lists in the path section | Built 2026-12-08; plays API added the same day, live after the next deploy and publish (see 9 below) |

Stages 2–4 depend only on the contract, so they can go ahead while the back end is still
changing. Stage 5 changes the contract (v2), so agree it with the data-engineering work first.
Stages 6–7 need the GraphRAG back end's API shape; stage 6 deliberately mocks it.

---

## Stage 1 in detail: foundation

**Goal:** `npm run dev` opens a minimalist page that loads the full current graph from a versioned
JSON file produced from `cleaned_boiler_room_data.parquet`. Nodes are coloured by Louvain
community and sized by weighted degree. Pan and zoom are smooth, and labels appear on zoom.
Loading and error states work. Typecheck, lint, tests and build all pass.

### 1.0 Prerequisites
- Install Node 24 LTS (includes npm). It is not on PATH at the moment.
- Confirm the defaults in the table above (React, npm, `web/` location).

### 1.1 Graph contract v1
The single source of truth for what the front end receives. It is mirrored by
`SCHEMA_VERSION`/exporter in Python and by the valibot schema in TypeScript. **A change to either
side is a contract change: bump `schemaVersion` and update this section.**

```jsonc
{
  "schemaVersion": 1,
  "graphVersion": "20261120T120000Z-3fa91c2e", // build id: compact UTC time + 8 hex of the content hash (contract part 2); optional when reading
  "generatedAt": "2026-11-20T12:00:00Z",      // ISO UTC
  "source": "cleaned_boiler_room_data.parquet", // provenance, free text
  "stats": { "nodes": 0, "edges": 0, "communities": 0 },
  "nodes": [
    {
      "id": "Ben UFO",          // = Node in graph_schema.md (artist name)
      "label": "Ben UFO",
      "x": 0.0, "y": 0.0,       // community-islands layout (src/web_layout.py), SEED=42, scaled to [-1000, 1000]
      "size": 3.2,              // node radius in the SAME units as x/y (drawn in graph space, scales with zoom); log of weighted degree, relative to node spacing
      "community": 0,           // warm-started Leiden (src/web_communities.py), ranked by size in THIS export (0 = largest); not stable across exports
      "communitySize": 412,
      "degree": 57              // weighted degree (sum of Weight in+out), for filtering/ranking
    }
  ],
  "edges": [
    { "source": "Ben UFO", "target": "Joy Orbison", "type": "played", "weight": 4 }
    // type ∈ played | remixed | collab | b2b
    // played/remixed are directed; collab/b2b undirected with source < target (as in graph_schema.md)
  ]
}
```

Notes:
- Arrays of objects are fine at the current size (low thousands of nodes). Stage 5 moves to a
  columnar or binary layout for 200k edges.
- Direction is derived from `type` on the client (one lookup table), so it is not repeated on
  every edge.
- There is no size filter in the export (unlike `network_analytics.py`'s `CommunitySize > 15`).
  The client filters using `communitySize`.

### 1.2 Python: the exporter (new files)

| File | Contents |
|---|---|
| `src/export_web_graph.py` | `build_web_graph(df) -> dict` (pure) and a `__main__` that reads `PATHS[...]` parquet and writes the JSON. It reuses `create_edglist` and `assign_communities` from `src/network_analytics.py` (no new edge logic). Layout uses igraph DrL (`layout_drl`, C implementation, seeded with `SEED`, weighted) on the undirected projection; networkx ForceAtlas2 builds dense n×n arrays (~1.8 GB each at 10.6k nodes) and is not usable, then is scaled to [-1000, 1000]. `size` = `1 + 2·log1p(degree)` (tune in stage 3). Writes compact JSON (`separators=(",", ":")`), with `x`/`y` rounded to 2 decimal places. |
| `src/utils/data_loading.py` (edit) | Add `PATHS.processed.web_graph` = `data/processed/web/graph.v1.json`. |
| `tests/test_export_web_graph.py` | Uses a tiny hand-made DataFrame. Checks that `schemaVersion` is present, node IDs are unique, every edge endpoint is a node, edge `type` is in the allowed set, undirected edges have `source < target`, positions are identical across two runs (seeded) and within bounds, and `stats` match the array lengths. |

Run: `uv run python -m src.export_web_graph`, then `uv run pytest tests/test_export_web_graph.py`.
Record the resulting node/edge counts and file size (raw and gzipped) in the decision log.

### 1.3 Front end scaffold: `web/`

```
web/
  .nvmrc                      # 24
  package.json                # scripts below; npm
  package-lock.json           # committed, never opened
  index.html                  # shell: title, theme-color, root div, no-JS message
  vite.config.ts              # react + tailwind plugins; manualChunks so sigma/graphology are a separate lazy chunk
  tsconfig.json               # strict, noUncheckedIndexedAccess, verbatimModuleSyntax
  eslint.config.js            # typescript-eslint strict + react-hooks
  .prettierrc
  scripts/sync-data.mjs       # copies ../data/processed/web/graph.v1.json → public/data/ (cross-platform, no bash)
  public/data/                # gitignored; the contract file is served at /data/graph.v1.json
  src/
    main.tsx                  # React root
    App.tsx                   # layout: header + full-bleed graph area; status overlay
    index.css                 # @import "tailwindcss"; design tokens (:root custom properties)
    config.ts                 # GRAPH_URL from import.meta.env.VITE_GRAPH_URL, default /data/graph.v1.json
    datasource/              # not `data/`: that name is blocked by the CLAUDE.md data rule
      contract.ts             # valibot schema for contract v1 + inferred TS types (single TS source of truth)
      source.ts               # interface GraphSource { load(signal: AbortSignal): Promise<GraphPayload> }
      staticFileSource.ts     # fetch + JSON parse + validate; typed errors (network / http / schema / version)
    graph/
      buildGraph.ts           # pure: GraphPayload → mixed graphology multigraph (directed + undirected); edge type stored as `kind` (Sigma reserves `type`) (edge key = `${type}:${s}->${t}`)
      edgeTypes.ts            # EDGE_TYPES table: directed?, label, display order
      style.ts                # pure: community → colour (placeholder palette until stage 3), size passthrough
    components/
      GraphCanvas.tsx         # lazy-loaded via React.lazy; creates/destroys a Sigma instance in useEffect;
                              #   graph lives in a ref, never in React state; labelRenderedSizeThreshold for LOD
      StatusOverlay.tsx       # loading skeleton / error with retry / empty graph
    hooks/
      useGraphData.ts         # state machine: idle → loading → ready | error; AbortController on unmount
  tests/ (or co-located *.test.ts)
    contract.test.ts          # valid sample passes; wrong version, missing field, unknown edge type fail
    buildGraph.test.ts        # node/edge counts, attributes copied, parallel typed edges kept separate
    fixtures/graph.sample.json# small hand-written contract file (~10 nodes)
```

`package.json` scripts: `dev`, `build` (`tsc -b && vite build`), `preview`, `typecheck`, `lint`,
`format`, `test` (vitest run), `data:sync`. Initial dependencies: `react`, `react-dom`, `sigma`,
`graphology`, `graphology-types`, `valibot`. Dev dependencies: `vite`, `@vitejs/plugin-react`,
`typescript`, `tailwindcss`, `@tailwindcss/vite`, `vitest`, `eslint`, `typescript-eslint`,
`eslint-plugin-react-hooks`, `prettier`.

Repository-level edits:
- `.gitignore`: `web/node_modules/`, `web/dist/`, `web/public/data/`.
- `.gitattributes`: `* text=auto eol=lf` for `web/` (Windows line endings).
- `CLAUDE.md`: add a short "Front end" block with commands (`cd web; npm run dev|test|typecheck|lint|build`)
  and "never open `web/node_modules`, `web/dist`, `package-lock.json`, `web/public/data`".
- `README.md` tech-stack section: link to this document.

### 1.4 Behaviour and design rules for stage 1
- **Data flow:** `useGraphData` → `StaticFileSource.load()` → valibot `parse` → `buildGraph` →
  `GraphCanvas` receives the graphology instance. React state holds only status, error and
  counts.
- **Performance:** the shell paints before Sigma/graphology are downloaded (lazy chunk). The
  budget is ≤ 100 KB gzipped initial JS, excluding the graph chunk. Report the chunk sizes from
  `vite build`.
- **States:** a loading skeleton, an error with a Retry button (shows which type of failure:
  network, HTTP status, schema, version), and an empty-graph message.
- **Accessibility baseline:** the canvas has `role="img"` with an `aria-label` summary ("Graph of
  N artists and M connections"), and the page has semantic landmarks. The accessible node list
  comes in stage 2.
- **Security:** no `innerHTML`. Labels are rendered by Sigma (canvas) or as React text only.

### 1.5 Definition of done (stage 1)
- [x] `uv run pytest tests/test_export_web_graph.py` passes; the export runs on the real parquet.
- [x] `npm run typecheck; npm run lint; npm test; npm run build` pass; bundle sizes recorded.
- [~] (render + labels verified via headless Edge screenshot; pan/zoom needs a manual check) `npm run dev`: the graph renders, pan/zoom work, and labels appear on zoom. Verified in a real
      browser (screenshot), not assumed.
- [x] (seen via the schema-error path: real data has an empty node id) Error path checked by renaming the data file (the Retry button shows).
- [x] Decision log updated with counts, file sizes and any changes to defaults.

### Out of scope for stage 1
Search, selection, filters, theming polish, chat, tiered loading, hosting.

---

## Stage 2 in detail: core interaction

**Goal:** find an artist, see who they're connected to and how, and move around the graph by
following those connections, with mouse or keyboard alone. The contract does not change.

### 2.1 Behaviour
| Action | Result |
|---|---|
| Type in the search box | Up to 20 matches, ranked exact > prefix > word-start > substring, then by weighted degree. Accents are ignored (`bjork` finds `Björk`). An empty query lists the 20 most connected artists. |
| ↑/↓ then Enter (or click a result) | Selects the artist; the camera centres on it; focus moves to the details panel heading. |
| Click a node | Selects it. Clicking empty canvas clears the selection. |
| Selection active | The artist and its neighbours stay coloured; everything else dims and loses its label; only the edges touching the artist are drawn, with arrowheads on directed ones. Neighbour labels are forced on when there are ≤ 40 of them. |
| Details panel | Name, community (with swatch, "Community 3 of 70 · 412 artists"), number of connected artists, the artist's sets (stage 10), and neighbour lists grouped by relation: *Played*, *Played by*, *Remixed*, *Remixed by*, *Collaborated with*, *Back to back with*. Each list is sorted by weight, shows 25 entries with "Show all", and every name is a button that selects that artist. |
| Escape | Closes the search list, then clears the query, then clears the selection. |
| URL | `?node=<id>` stays in sync (`history.replaceState`, so Back isn't flooded). Opening a link selects that artist; an unknown id is dropped. |
| Screen readers | An `aria-live` region announces "Selected X, N connected artists". The search box is an ARIA 1.2 combobox; it is the accessible, keyboard-operable list of nodes. |

### 2.2 Files
| File | Contents |
|---|---|
| `web/src/graph/search.ts` (+ test) | Pure: `createSearchIndex(graph)`, `searchNodes(index, query, limit)`. |
| `web/src/graph/neighbours.ts` (+ test) | Pure: `neighbourGroups(graph, id)` → relation groups (see the table above), using edge direction and `kind`. |
| `web/src/graph/highlight.ts` (+ test) | Pure: `selectionReducers(graph, id)` → Sigma `nodeReducer`/`edgeReducer` for dimming and highlighting. |
| `web/src/state/url.ts` (+ test) | Pure: read/write the `node` query parameter. |
| `web/src/components/GraphExplorer.tsx` | New lazy-loaded root of the graph view. It builds the graph and search index once, owns the selection and URL sync, and lays out the canvas, search box, details panel and live region. It replaces `GraphCanvas` as the lazy import in `App.tsx`, so all of this stays out of the initial bundle. |
| `web/src/components/GraphCanvas.tsx` (edit) | Takes `graph`, `selectedId`, `onSelect`; applies the reducers, handles click events, and moves the camera (no animation under `prefers-reduced-motion`). |
| `web/src/components/SearchBox.tsx` | Combobox. |
| `web/src/components/DetailsPanel.tsx` | Side panel; on small screens it becomes a bottom sheet. |
| `web/playwright.config.ts`, `web/e2e/*.spec.ts` | End-to-end tests against the dev server, using the installed Edge (`channel: 'msedge'`, nothing to download). The graph request is stubbed with the sample fixture, so the tests don't depend on the real data. |

New dev dependencies: `@playwright/test`, `@axe-core/playwright`. New script: `npm run e2e`.

### 2.3 End-to-end tests
1. Keyboard only: Tab to search → type → ↓ → Enter → panel heading shows the artist, URL has
   `?node=` → activate a neighbour button → panel switches → Escape → panel closes.
2. Deep link `?node=…` opens with the panel showing.
3. axe reports no violations, on the initial view and with the panel open.
4. A graph request returning HTTP 500 shows the error alert with Retry.

### 2.4 Definition of done (stage 2)
- [x] Typecheck, lint, 24 unit tests, 5 e2e (×3 repeats) and build pass; initial JS 73 KB gzip unchanged, graph chunk 43 KB.
- [x] Checked via Playwright-driven Edge screenshots on real data (search, deep link, neighbour). Canvas click and hover checked only via e2e and code, not by eye.
- [x] Decision log updated.

---

## Stage 3 in detail: layout first, then visual design

Priority (user, 2026-11-21): **layout quality comes first**. It must be easy to explore, and it
must still work when the graph is about 10× larger (~100k nodes, ~200k edges).

### 3.1 Layout: community islands (done)
What the data looks like (2026-11-21): one giant component (99% of nodes); 35% of nodes have
exactly one neighbour and 68% have at most two; about 70 evenly sized Louvain communities
(the largest is 5.5% of nodes); 24% of edges cross between communities. A single force layout
of all of this is a round hairball (stage 1).

`src/web_layout.py` → `community_layout`, the exporter's default:
1. **Community map:** each community becomes one node (weight = edges between communities),
   laid out with igraph Fruchterman-Reingold.
2. **Islands:** each community's core (non-leaf) nodes are laid out on their own, with a weak
   pull towards the island centre (`GRAVITY`) so weakly connected hubs don't drift to the rim.
   Each island is a circle whose area is proportional to its member count. One layout unit is
   the typical spacing between neighbouring nodes.
3. **Leaves:** a node with exactly one neighbour is placed on a ring around that neighbour, not
   laid out by force (a third of all nodes at almost no cost; hubs stay visible).
4. **Packing:** the circles are pulled towards the centre and pushed apart (`separate_circles`)
   until none overlap, with a gap of 45% of the smaller island's radius (`ISLAND_GAP`).

Scaling: the cost is many small layouts instead of one big one, so it grows roughly linearly
with the number of communities. The export takes **4.4 s** (DrL took 13 s). Islands also match
stage 5's per-community chunked loading.

Front-end changes that go with it:
- **Sizes in graph space:** Sigma's `itemSizesReference: 'positions'` and
  `zoomToSizeRatioFunction: Math.sqrt`. Nodes scale with zoom like map features, but more slowly
  than distances, so artists separate as you zoom in. The exporter sets `size` relative to node
  spacing (`NODE_BASE`, `NODE_GROWTH`), and edge thickness comes from the smallest node size.
- **Edge level of detail:** edges inside islands always show. Edges between communities (24%
  of edges; the communities are weak, so these muddy the map) are hidden until you zoom in 5×
  (camera ratio 0.2). Even then, only those with an end on screen are drawn, in a dimmer blue,
  recomputed 120 ms after the camera settles (about 900 drawn instead of 5,000 at 6×).
- **Selection zoom:** fits the artist's same-community neighbourhood to 42% of the view
  (`graph/focus.ts`), instead of using one fixed zoom level.

### 3.2 Links between islands, and island labels (done)
Weight alone can't rank links between communities: 97% of the 5,088 have weight 1.
- **Deep zoom (camera ratio below 0.2):** links between communities are ranked by
  *specificity*, weight / √(degree A × degree B) (`graph/crossEdges.ts`), which favours a rare
  link between niche artists over yet another link from a hub. Each on-screen artist shows its
  top 3, with at most 300 lines overall (at 6× zoom on Skrillex's island: 300, was 887).
- **Overview and mid zoom:** one line per pair of linked islands, edge to edge, thicker and
  more opaque the more artist links it summarises; the strongest 40 pairs
  (`computeBundles`). Hidden when zoomed in or when an artist is selected.
- **Island labels:** each island's top 2 artists by weighted degree (3 for islands at least
  90 px across), above the island, with a dot in the island colour and the text in the text
  colour plus a background halo. Only islands at least 28 px across on screen are labelled,
  placed greedily from the largest down and skipped if they would overlap
  (`graph/labelPlacement.ts`); more appear as you zoom in.
- **Drawing:** both are drawn on two extra 2D canvases in Sigma's layer stack
  (`components/islandOverlay.ts`), not as fake nodes, so search, stats and clicks see only
  artists. Sigma doesn't size canvases added with `createCanvas`, so the overlay sizes them.

### 3.3 Layout stability across data refreshes (done)
The exporter saves `data/processed/web/layout_state.json`: stable island keys, island centres
and radii, and core nodes' island-local positions. The next export warm-starts from it
(`--relayout` for a fresh map). See `LayoutState` in `src/web_layout.py`.
- Communities are matched to previous islands by core-member Jaccard overlap (≥ 0.3,
  one-to-one). Matched islands keep their key, their place on the map and their members'
  positions. Unmatched islands made mostly of known artists are put back where those artists
  were. New islands go next to the islands they link to most. Overlaps are then only pushed
  apart (no pull towards the centre).
- New core artists go to the mean of their placed neighbours. Leaves follow their neighbour.
- Unchanged data gives an identical map (70/70 islands, 6,785/6,785 core artists unmoved).

Simulated refresh (sets before 2024-06-01, then all sets; +3% rows):

| | Median move | 90th percentile |
|---|---|---|
| Fresh layout | 52% of map width | 78% |
| Warm start | 6% | 44% |
| … artists in the same island as before | 4% | 7% |
| … artists whose community changed (3,278 of ~6,600) | 22% | 56% |

What remains is **community churn, not layout**: Louvain re-splits weak communities from
scratch on every run. Experiment (same refresh):

| Community detection | Churn | Modularity |
|---|---|---|
| Louvain (current, `network_analytics`) | 37.4% | 0.761 |
| Leiden, fresh | 39.6% | 0.771 |
| Leiden, warm-started from the previous membership (igraph, already a dependency) | 10.9% | 0.770 |

**Decision (2026-11-22): the web export uses warm-started Leiden** (`src/web_communities.py`).
The legacy Graphistry pipeline keeps Louvain, so the two no longer give identical communities.
- Leiden starts from last run's membership, stored per artist in the layout state (state
  version 2). Passes repeat until the partition is a fixed point, so unchanged data gives an
  identical map. One pass alone kept flipping 7–45 boundary artists per rerun.
- Same simulated refresh, end to end: community churn 12% (fresh Leiden 31%). Artists move a
  median 1.8% of map width (was 6% with Louvain, 52% fresh). 60 of 65 islands are kept.
- **Note: communities drift.** Warm starts keep the front end stable but slowly diverge from
  what a fresh detection would find. Every few months the back end should recompute them from
  scratch: `uv run python -m src.export_web_graph --fresh-communities`. The layout still warm-starts,
  so surviving islands keep their place; on unchanged data this moved only 21 of 6,785 core artists.
  `--relayout` resets both communities and layout. This is a back-end task: README TODO 11 and
  `docs/backend_deisgn.md`.

### 3.4 Theme and polish (done)
- **Themes.**
  - Dark and light. Dark is the default, whatever the system preference; the viewer can switch with the header toggle, and the pick is stored on the device.
  - DOM tokens live in `index.css`. Dark is the base; light applies only on `data-theme='light'`.
  - Canvas colours are one `GraphPalette` per theme (`src/graph/style.ts`). A switch recolours the graph in place (`applyPalette`), keeping the camera and the selection.
  - The light categorical steps were validated with the dataviz validator on `#f5f6f8`.
  - An e2e test checks that the CSS tokens match the palette in both themes.
- **Legend** (collapsible, bottom left): the top 10 communities named after their most connected artist, other communities, size, lines and island links, and the edge styles in a selection.
- **Edge-type styling in a selection:**
  - played/remixed: muted lines with arrowheads (towards the track's artist);
  - collab/b2b ("worked together"): brighter plain lines, drawn on top.
- **Selection centring:** in the area the details panel leaves free (right panel on desktop, bottom sheet on phones; `freeArea`). With a phone's sheet open the Islands/Filters buttons hide and the area also starts below the search and Ask buttons, so the artist isn't centred behind them. Closing an artist or a link's songs on a phone goes straight back to the map and doesn't focus the search box (that raises the keyboard and the artist list); on desktop, closing the songs steps back to the artist. Touch-first devices (`pointer-coarse:`) get 44px targets. This fixed a latent bug: Sigma's coordinate conversions are stale until it processes the reducer change, so the effect now calls `renderer.refresh()` first.
- **Zoom controls** (bottom left) with keyboard shortcuts `+`, `-` and `0` (fit). Reduced motion moves the camera instantly; Sigma's animations divide by a 0 duration.
- **Loading skeleton:** faint islands and a header placeholder.
- **Skipped (decision):** colouring more than the top 10 communities. It's fine as is for now.

### 3.5 Remaining
1. Playwright screenshot comparisons (catch unintended visual changes).
2. ~~An accessible list of islands~~ Done in stage 4 (the Islands list).
3. Frame-rate check while panning, at 10× synthetic scale.

---

## Stage 4 in detail: filters and exploration (done, except dates)
All client-side on contract v1; no contract change.
- **Islands** (button under the search box): every community, largest first, named after its
  top artists, with its size. Picking one flies the camera to it, dims everything else and
  draws only links inside it. Escape (or "Show every island") steps back.
  - This is also the accessible island list from 3.5: the canvas labels' content as buttons.
- **Filters:**
  - by link type (played, remixed, collaborated, back to back);
  - by "linked at least N times" (1–5).
  - Failing links are hidden, and so are artists left without a visible link, so a filter shows its own network (e.g. only back-to-back sets: 47 links). Island-to-island links follow the filter.
  - The count of artists shown is announced. Reset restores everything.
- **Path between two artists** (in the details panel):
  - Pick a second artist. Breadth-first search finds the fewest-links path, following links in either direction and respecting the filters. Directed links are read in the walking direction ("was remixed by").
  - Only the path is drawn, bright, and the camera fits all of it. Each step is a button that selects that artist.
  - Says so when the two artists aren't connected.
- **Code:**
  - `src/graph/filters.ts`, `src/graph/paths.ts`, and `viewReducers` in `highlight.ts` (precedence: path > selection > island > filter);
  - components `ExploreTools`, `IslandList`, `FilterPanel`, `PathFinder`.
- **Not done:**
  - **Date range:** needs the back end (README TODO 10, contract part 5).
  - Filters, the picked island and the path aren't in the URL yet (only `?node=`).
- **Tests:** unit tests for filters, paths and both view modes; e2e for the island list, the filters (with axe) and the path (with axe).

## Stage 6 in detail: chat UI (mocked)
Built to contract part 6 against recorded streams; the real endpoint arrives in stage 7.
- **Where:** "Ask the graph" button under the search box opens the chat in a right-hand rail it
  shares with the details panel; the camera centres selections beside the whole rail. On phones
  the rail is a bottom sheet showing one panel (chat wins). Closing the chat keeps the conversation.
- **Code** (`web/src/chat/`, all pure except the hook):
  - `sse.ts` SSE parser (the chat is a POST, so no `EventSource`); `events.ts` valibot schemas per
    event, unknown types ignored, malformed known ones end the turn;
  - `transport.ts` the `ChatTransport` seam (`fetch` to `VITE_CHAT_URL`, or the mock when unset)
    and `streamChat` (HTTP errors, `Retry-After`, cut streams, abort);
  - `state.ts` reducer: `pending → streaming → done | stopped | error`, retry in place;
  - `request.ts` history (answered turns only, newest kept, 20 messages / 16,000 characters);
  - `markdown.ts` parser for the contract's subset, rendered as React elements (no `innerHTML`,
    no dependency); `links.ts` the `node:` / `island:` / `path:` / `https:` schemes;
  - `mockStreams.ts` + `mockTransport.ts` (own 1.8 KB gzip chunk): recorded streams played in
    byte chunks with delays; picked by keyword (`connect`/`path`, `island`, `fail`, `busy`,
    `long`, else an artist answer). They are the back end's reference examples (6.6, item 13).
  - UI: `components/chat/ChatPanel.tsx`, `ChatMarkdown.tsx`; `graph/paths.ts` `pathThrough`
    draws a given path, falling back to the fewest-links path.
- **Behaviour:** Enter sends, Shift+Enter new line, Escape stops an answer or closes the chat
  (never clears the selection); Stop keeps the partial answer; follows the stream unless the user
  scrolled up; progress and the finished answer (as plain text) go to a polite live region, not
  every token. `focus` events with `kind: "nodes"` select the first artist (no multi-artist
  highlight yet).
- **Tests:** `chat.test.ts` (parser at every split point, events, stream errors, reducer, history,
  Markdown, links, every recorded stream valid); `e2e/chat.spec.ts` (links and chips move the
  map, path and island links, Stop, Escape, error + Retry, rate-limit countdown, debug tools,
  axe).
- **Known limit:** fitting a path never zooms out past the whole-map view (ratio 1), so with both
  panels open a path spanning the whole map (only in the tiny test fixture) isn't fully framed.

## Stage 9 in detail: edge songs (built on a mock)
**Switch:** `--mode published` uses the real API (`/api/v1`), and offers songs only if the loaded
graph has `playsHash` (published with its plays); `VITE_PLAYS_URL` overrides the base URL. Other
modes show sample rows, labelled "Sample data". The chat back end ignores `context.selectedEdge`
for now, so it accepts it.
**Goal:** see *why* two artists are linked: the actual plays behind an edge. Click an edge and
get the sets and songs; on a path, see the songs of every step.

**Decisions (2026-12-06, user):**
- **Delivery: a per-edge API call**, not a file. Plays are not in contract v1 (an edge only has
  `weight`, the play count), and are fetched on demand. So this depends on the back end API
  (stage 7); the front end builds against a mock first, as stage 6 did for chat.
- **Edge targets:** edges can be hovered and clicked when zoomed in (camera ratio < 0.2, where
  edges between islands also appear) **and** whenever they are drawn for a selection, path or
  island, at any zoom. The overview has no edge hover.
- **Rows:** `Date · DJ · Artist – Track`, newest first, grouped by set.
- **Path songs:** per step, grouped by edge, collapsed, with a scroller when long.

### 9.1 What an edge's plays mean
There is no "DJ played artist's track" edge in the graph (graph_schema.md): the song list has to
carry the track, its original artist and any remixer, whatever the edge type.

| Edge | One play is… | Row shows |
|---|---|---|
| `played` DJ → remixer | the DJ played a remix/edit by the remixer, in one set | date, DJ, `Artist – Track (Remixer remix)` |
| `remixed` remixer → artist | a remix by the remixer of the artist's track | same row; the DJ is whoever played it |
| `collab` | a track credited to both artists | same row |
| `b2b` | a track played in a set by both DJs | same row, DJs shown as `A & B` |

(Exact `collab` and `b2b` semantics to be confirmed against `build_play_edges` before the
endpoint is agreed.) A *set* has no id in the data: it is identified by DJ plus date. The
`weight` shown on an edge equals the number of plays, so the list length can be checked
against it (`total` in the response).

### 9.2 Behaviour
| Action | Result |
|---|---|
| Hover an edge (in the allowed states above) | Edge brightens and thickens, pointer cursor, like node hover. Hover is a colour/width change only, so reduced motion needs no special case. |
| Click an edge | Selects the edge: it stays highlighted, both ends stay coloured, the rest dims (as for a node selection). The panel shows **Songs on this link**. Clicking empty canvas or Escape clears it. |
| Keyboard | Edges are reached from the panel, not the canvas: every neighbour row in the details panel gets a "Songs (N)" button, and every path step has one. This is the accessible route; canvas edge hit-testing is a mouse/touch extra. |
| Panel content | Heading `A → B` with the relation ("Ben UFO played Skrillex remixes"), play count, then sets newest first: `2019-03-02 · Ben UFO · 3 tracks`, each with `Artist – Track (Remixer remix)` lines. DJ and artist names are buttons that select that node. |
| Long lists | Fixed-height scroll region (focusable, labelled), first 50 plays, then "Load more" (cursor paging). Count is announced via the live region. |
| Path section | Under each step: a collapsed "N songs" disclosure with `Artist – Track` entries in a scroll region (max height about 12 lines). A song is a button that opens that edge's full detail. A "songs" request covers the whole path in one call. |
| Loading and errors | Skeleton rows while loading; error with Retry (same kinds as `GraphLoadError`); `404` for an edge not in this graph version says "This link changed in a newer map". |
| URL | `?edge=<type>:<source>-><target>` stays in sync with `replaceState`, next to `?node=`; an unknown edge is dropped. |
| Chat | `context.selectedEdge` (contract part 6.1) is sent with each message; chat answers may cite plays in text, with no new link schemes. |

### 9.3 Code
| File | Contents |
|---|---|
| `web/src/datasource/playsContract.ts` | valibot schemas for the plays responses (part 5). |
| `web/src/datasource/playsSource.ts`, `mockPlays.ts` | `PlaysSource` seam: the API source, and the mock (its own 0.6 KB chunk). |
| `web/src/graph/plays.ts`, `edgeHit.ts` | Pure: row text, grouping by set, link wording; when links are hoverable. |
| `web/src/graph/highlight.ts` | Hovered and open links. Precedence: open link > path > selection > island > filter. |
| `web/src/components/GraphCanvas.tsx` | Sigma edge events, hover and click, camera to an open link. |
| `web/src/components/EdgeSongsPanel.tsx`, `PathSongs.tsx` | The songs panel (replaces the details panel while open) and the per-step lists. |
| `web/src/hooks/usePlays.ts` | Cursor paging for one link; one batch request per path; abort on change. No client cache (the API sends `ETag`). |

### 9.4 Back end ask
Specified in contract part 5 ("Edge plays") and part 6.1 (`context.selectedEdge`), kept
identical in `docs/backend_deisgn.md`. Served through the site's Worker like the rest of
`/api/*` (same origin, no CORS).

### 9.5 Tests and definition of done
- Unit: edge hit rules, reducer precedence, plays schema (sample file validates), paging and
  abort in the hook, row formatting (remixer in brackets, `A & B` DJs).
- E2E (mock source): hover is gated by zoom and selection; click shows the panel; keyboard route
  through the neighbour "Songs" button; path section scrolls and its songs open the edge; error
  and Retry; axe on the panel and on a long list.
- Done when: typecheck, lint, tests, e2e, build and budget pass; the mock-based UI is checked by
  eye on real data once the API exists.

### 9.6 Open questions
- Does the back end's `collab`/`b2b` play carry a track, and how are featured artists shown
  (README Known Issue 16)?
- Should rows link out to the source tracklist page (needs the URL kept by the scraper)?
- The remixer is appended to a row only when the title doesn't already name them.
- Not yet checked by eye: the hover highlight and thin-edge targeting on real data.
- Is hit-testing thin edges good enough on touch? If not, the panel route is the only one on phones.

## Stage 8 in detail: hosting and CI
**Decisions:** Terraform for infrastructure; London (`eu-west-2`) for AWS. Hosting moved from
CloudFront to **Cloudflare** on 2026-12-02 (AWS would not verify the account for CloudFront;
backend build plan, Phase 2). Site at `https://map.deepsets.io`.

- **One Cloudflare Worker** (`web/worker/index.ts`, config `web/wrangler.jsonc`):
  - static assets from `dist/`, served by Cloudflare's asset handler without running the Worker
    (free, unlimited); a missing file is a 404 (no SPA fallback: state is in `?node=`);
  - `/graph/*` only runs the Worker (`run_worker_first`): it reads `graph/v1/<name>.json` from
    the R2 bucket `boiler-room-graph` (binding `GRAPH`), passes through the publisher's
    `Content-Type`/`Cache-Control`, and caches at the edge keyed by path (query strings can't
    force R2 reads). Same origin, so no CORS and `connect-src 'self'` is enough;
  - custom domain `map.deepsets.io` (DNS record + certificate created by `wrangler deploy`);
    no `workers.dev` or preview URLs.
- **`infra/edge/`** (Terraform, Cloudflare provider): the `deepsets.io` zone and the R2 bucket.
  `infra/pipeline/` (AWS) holds the private bucket (layout state, lineage).
- **Security headers** have one source, `web/security/headers.json`, turned into headers by
  `web/security/securityHeaders.ts`: the build emits Cloudflare's `_headers` file (CSP, HSTS
  2 years without preload, nosniff, `X-Frame-Options: DENY`, referrer and permissions policies),
  the Worker adds the same to `/graph/*`, and `vite preview` sends them (minus HSTS).
  `e2e/production.spec.ts` loads the production build under them and fails on any CSP violation.
- **Cache policy:** `assets/*` (hashed) `immutable`, one year (`_headers`); `index.html`
  revalidated (Cloudflare's default for assets); `graph/v1/latest.json` 60 s; versioned graph
  files one year, immutable. The build emits `.assetsignore` so the local-dev copies in `data/`
  and `graph/` are never uploaded. Checked 2026-12-04: after a deploy that renamed the main
  chunk, the previous deploy's chunk still returned 200, so open tabs keep lazy-loading; no
  reload-on-chunk-error handler needed.
- **Graph data:** published by the back end (`src/publish_graph.py --target s3`, see
  docs/pipeline_map.md). Production builds use `--mode published` (`npm run build:published`).
- **CI** (`.github/workflows/web.yml`): typecheck, lint, format check, unit tests, build, bundle
  budget (`npm run budget`: entry ≤ 100 KB, any chunk ≤ 80 KB, CSS ≤ 15 KB, all JS ≤ 180 KB gzip),
  Playwright with axe on Chromium (Edge locally). A push to `main` that passes them deploys
  (`npm run deploy` with the `production` environment's `CLOUDFLARE_API_TOKEN`), then smoke-tests
  the live headers. The graph is published separately (`.github/workflows/publish-graph.yml`).

**Runbook**
1. Infrastructure: `infra/bootstrap`, `infra/account`, `infra/pipeline`, `infra/edge` (each:
   copy `backend.hcl.example` → `backend.hcl`, `init "-backend-config=backend.hcl"`, `plan`,
   `apply`). `infra/edge` needs `CLOUDFLARE_API_TOKEN`.
2. Data: `uv run python -m src.refresh_web_graph --target s3` (docs/pipeline_map.md).
3. Site: `npm run deploy` (builds with `--mode published`, then `wrangler deploy`; first time
   `npx wrangler login`). Local check of the Worker: `npm run worker:dev`.

## Front end ↔ back end contract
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

## Decision log
| Date | Decision |
|---|---|
| 2026-11-20 | The front end consumes a Python-exported graph contract, not the raw parquet; layout and communities are precomputed (`SEED=42`). |
| 2026-11-20 | The front end lives in `web/` (Python stays in `src/`). |
| 2026-11-21 | Package manager: npm instead of pnpm (pnpm caused setup issues). |
| 2026-11-21 | Layout with python-igraph DrL (networkx ForceAtlas2 is dense O(n²) memory). Current graph: 10,601 nodes, 21,466 edges. |
| 2026-11-21 | ESLint 10 (9 is EOL). Bundle: initial JS 73 KB gzip, lazy graph chunk 39 KB gzip. Graph file 2.85 MB raw / 0.46 MB gzip. |
| 2026-11-21 | Edge colour is opaque (pre-blended): rgba edges rendered near-white on Sigma's transparent canvas. |
| 2026-11-21 | **Blocker:** `cleaned_boiler_room_data.parquet` predates the Known Issue 1 fix (84 blank name cells → empty-string hub node), so contract validation rejects the export. Fix by re-running `src/clean_br_data.py`. Front end checked with a temporary export (blanks nulled in memory: 10,599 nodes, 21,328 edges, 74 communities). |
| 2026-11-21 | Stage 3 notes: DrL gives a round hairball; only the top 7 of ~74 communities are coloured. Try log-weighted / tuned DrL or ForceAtlas2 (graphology, offline in Node) and a better palette strategy. |
| 2026-11-21 | Stage 2: camera targets are computed from graph coordinates (`graphToViewport` → `viewportToFramedGraph`), because `getNodeDisplayData` can briefly hold raw coordinates after `setSetting` (sent the camera off-screen). The first focus on a new renderer jumps instead of animating (an early animation was cut short). Custom dark hover label (Sigma's default is a white box). Dev-only `window.__sigma` for debugging. |
| 2026-11-21 | E2E: Playwright + axe on the installed Edge (`channel: 'msedge'`, SwiftShader WebGL); graph stubbed with the fixture. One failure in the first 15 repeated runs (not reproduced in 35 since); watch for flakiness. |
| 2026-11-21 | Stage 3 notes: centre the selection in the area left of the details panel; hub artists' leaf neighbours sit on top of them (layout), so their edges are hard to see. |
| 2026-11-21 | Stage 3 layout: community islands (`src/web_layout.py`) replace whole-graph DrL; 4.4 s export; scales with the number of communities. Contract v1 shape unchanged, but `size` now means radius in coordinate units (sizes drawn in graph space); exporter and front end changed together. |
| 2026-11-21 | Stage 3 tuning (user feedback): looser island packing (gap 0.45); communities outside the top 10 in slate blue `#6f7fa3` (4.9:1, was grey 3.1:1); edges dark blue `#22304a`, cross-community edges dimmer `#1a2436`; cross-community edges only below camera ratio 0.2 and only with an end on screen; selection fills 42% of the view. |
| 2026-11-22 | Cross-community links ranked by specificity (weight / √(deg·deg)), top 3 per on-screen artist, cap 300; overview shows the 40 strongest island-to-island links and greedy-placed island labels (top artists) on extra 2D canvas layers. |
| 2026-11-22 | Layout warm-starts from `layout_state.json` (stable island keys, Jaccard matching, re-formed islands placed where their members were). Residual instability is Louvain churn (37% of artists change community on +3% data); warm-started Leiden measured at 11%, decision pending. |
| 2026-11-22 | Web communities: warm-started Leiden iterated to a fixed point (`src/web_communities.py`), membership kept in the layout state (v2). Refresh churn 12%, median move 1.8%. `--fresh-communities` for the periodic fresh recompute (back end, every few months). Front end ↔ back end contract written (this doc and `docs/backend_deisgn.md`). |
| 2026-11-22 | Stage 3 polish: dark/light themes (`GraphPalette` per theme, recoloured in place), legend, edge-type styling in selections, selection centred beside the details panel, zoom controls, loading skeleton. Community colouring beyond the top 10 skipped (user decision). E2E capped at 4 workers: at 8 the SwiftShader pages timed out on first load. |
| 2026-11-22 | Stage 4: island list (doubles as the accessible island list), link-type and repeat filters (artists without a visible link hidden), and fewest-links path between two artists (BFS, direction ignored, filter-aware). Date filter waits for the back end. Stage 5 (scale) deferred until the scrapers grow the data (README TODO 12). |
| 2026-11-23 | Chat API agreed (contract part 6): streamed POST (SSE), stateless (client sends history), context is a snapshot of the UI state (the LLM does all text interpretation), Markdown links with `node:`/`island:`/`path:` schemes, map moves only on click, tool events for debugging, thumbs up / down. Back end built by the project owner. |
| 2026-11-25 | Stage 6: chat UI on recorded mock streams. Own Markdown-subset parser instead of react-markdown (~40 KB gzip, and everything beyond the subset would need sanitising). Chat shares a right rail with the details panel so camera centring covers both. Answer links use `aria-label` (visible text first): a hidden `sr-only` span made Chrome insert a stray space in the name. Graph chunk 58 KB gzip. |
| 2026-11-26 | Stage 8: Terraform in `eu-west-2`, CloudFront default domain for now, OIDC deploys from GitHub Actions on `main`. CSP `script-src 'self'; style-src 'self'` holds for the production build (tested). Budgets enforced in CI. `npm run e2e` now builds first (the production project serves `dist`). |
| 2026-12-06 | Stage 9 (edge songs) planned. Plays are fetched per edge from the API, not shipped in the graph contract (user decision), so it waits for stage 7 and is built on a mock first. Edges hoverable/clickable when zoomed in (ratio < 0.2) or when drawn for a selection/path/island. Rows `Date · DJ · Artist – Track` grouped by set; path section is per step, collapsed, scrollable. Keyboard route is via the details panel, not the canvas. Contract additions: part 5 edge plays endpoints, part 6.1 `context.selectedEdge`. |
| 2026-12-08 | Stage 9 built on a mock source; switched off in the `published` build until `VITE_PLAYS_URL` is set, so no sample songs reach visitors. An open link draws above a path (changed from the plan). |
| 2026-11-23 | Graph versioning proposed: precomputed offline, never per visit; one `graphVersion` (`<generatedAt>-<sha8>`) shared by file name, `latest.json`, layout state, chat and UI; S3 + CloudFront storage (details in `docs/backend_deisgn.md`, Architecture). Front end to follow `latest.json` in production. |
| 2026-12-26 | Stage 10 (artist sets) built. One static sets file per graph build next to the graph (`graph/v1/<graphVersion>.sets.json`, ~0.25 MB gzip), fetched on the first artist opened and shared after that, rather than an API or extra fields on every node. Both lists for every artist (as DJ, and sets where their tracks were played, minus their own); 5 rows then "Show all"; one YouTube link per set, no thumbnails. Links rendered only if they are 1001tracklists or YouTube URLs. Details come from the new silver `sets_table` (with the track table's `DJ` names, for search and joins). |
