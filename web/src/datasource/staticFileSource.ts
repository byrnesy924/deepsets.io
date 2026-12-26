import { isPointerLike, parseGraphPayload, parsePointer, type GraphPayload } from './contract';
import { GraphLoadError } from './errors';
import type { GraphSource } from './source';

type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

/**
 * Loads the whole graph from one JSON file, or follows a pointer to it.
 *
 * `url` may name the graph itself (local dev: `/data/graph.v1.json`) or the pointer
 * `graph/v1/latest.json` (production; contract part 2). A pointer is recognised by its shape
 * and its `url` is resolved against the pointer's own URL, so it works on any host and under
 * any prefix. One extra request of ~150 bytes; a plain graph file costs nothing extra.
 * `fetchFn` is injectable for tests.
 */
export function createStaticFileSource(
  url: string,
  fetchFn: Fetch = (input, init) => fetch(input, init),
): GraphSource {
  async function fetchJson(target: string, signal: AbortSignal): Promise<unknown> {
    let response: Response;
    try {
      response = await fetchFn(target, { signal });
    } catch (err) {
      if (signal.aborted) throw err; // cancelled by us (unmount/retry): not a failure
      throw new GraphLoadError('network', `Could not reach ${target}.`, { cause: err });
    }
    if (!response.ok) {
      throw new GraphLoadError('http', `${target} returned HTTP ${response.status}.`);
    }
    // A missing file in the Vite dev server comes back as index.html with status 200.
    if (!response.headers.get('content-type')?.includes('json')) {
      throw new GraphLoadError(
        'http',
        `${target} did not return JSON. Is the graph file missing? Run "npm run data:sync".`,
      );
    }
    try {
      return await response.json();
    } catch (err) {
      if (signal.aborted) throw err;
      throw new GraphLoadError('parse', `${target} is not valid JSON.`, { cause: err });
    }
  }

  return {
    async load(signal): Promise<GraphPayload> {
      const base = new URL(url, globalThis.location?.href ?? 'http://localhost/');
      const json = await fetchJson(url, signal);
      if (!isPointerLike(json)) return { ...parseGraphPayload(json), sourceUrl: base.href };

      const pointer = parsePointer(json);
      // Relative to the pointer, not the page (fetch alone would resolve against the page).
      const graphUrl = new URL(pointer.url, base).href;
      const payload = {
        ...parseGraphPayload(await fetchJson(graphUrl, signal)),
        sourceUrl: graphUrl,
      };
      if (payload.graphVersion !== pointer.graphVersion) {
        throw new GraphLoadError(
          'schema',
          `Pointer names ${pointer.graphVersion} but the file is ${payload.graphVersion}.`,
        );
      }
      return payload;
    },
  };
}
