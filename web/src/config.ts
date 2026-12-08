/**
 * Where the graph lives: the graph file itself, or the pointer `graph/v1/latest.json` that names
 * it (contract part 2; StaticFileSource tells them apart). VITE_GRAPH_URL overrides.
 * - default: `data/graph.v1.json` (`npm run data:sync`)
 * - `npm run dev -- --mode published`: the pointer, from the locally published fake bucket
 */
export const GRAPH_URL: string =
  import.meta.env.VITE_GRAPH_URL ??
  `${import.meta.env.BASE_URL}${import.meta.env.MODE === 'published' ? 'graph/v1/latest.json' : 'data/graph.v1.json'}`;

/** The public repository, linked from the header. Update if the repo is renamed. */
export const SOURCE_URL = 'https://github.com/byrnesy924/deepsets.io';

/**
 * Base URL of the chat API (ends in /api/v1). VITE_CHAT_URL overrides.
 * - `--mode published` (production, `npm run build:published`): `/api/v1` on the same origin,
 *   which the site's Worker passes to the chat Lambda; in `npm run dev -- --mode published`,
 *   Vite forwards it to a local back end (vite.config.ts).
 * - otherwise (plain `npm run dev`, tests, e2e): null, so the chat plays recorded mock streams
 *   and the UI works without a back end.
 */
export const CHAT_URL: string | null =
  import.meta.env.VITE_CHAT_URL ||
  (import.meta.env.MODE === 'published' ? `${import.meta.env.BASE_URL}api/v1` : null);

/**
 * Edge songs (stage 9). VITE_PLAYS_URL (ends in /api/v1) overrides.
 * - `--mode published`: `/api/v1`, answered by the site's Worker (worker/plays.ts); offered only
 *   for a graph that has `playsHash`, i.e. one published with its plays;
 * - otherwise: made-up sample rows. Never shown to visitors.
 */
export const PLAYS_URL: string | null =
  import.meta.env.VITE_PLAYS_URL ||
  (import.meta.env.MODE === 'published' ? `${import.meta.env.BASE_URL}api/v1` : null);
export const PLAYS_MOCKED = PLAYS_URL === null;
