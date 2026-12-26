// Where the artist sets come from: one static file per graph build, fetched the first time an
// artist panel opens and then kept for the session (all artists share it).
import { GraphLoadError } from './errors';
import { type SetsFile, parseSetsFile } from './setsContract';

type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export type SetsSource = {
  /** Resolves to the validated file; rejects with GraphLoadError (or an AbortError). */
  load(signal: AbortSignal): Promise<SetsFile>;
};

/** The sets file sits next to the graph file: `…/graph.v1.json` -> `…/graph.v1.sets.json`,
 * `graph/v1/<graphVersion>.json` -> `graph/v1/<graphVersion>.sets.json`. */
export function setsUrlFor(graphUrl: string): string {
  const url = new URL(graphUrl, globalThis.location?.href ?? 'http://localhost/');
  url.pathname = url.pathname.replace(/\.json$/, '.sets.json');
  url.search = '';
  return url.href;
}

async function fetchSets(url: string, fetchFn: Fetch): Promise<SetsFile> {
  let response: Response;
  try {
    response = await fetchFn(url);
  } catch (err) {
    throw new GraphLoadError('network', `Could not reach ${url}.`, { cause: err });
  }
  if (!response.ok) throw new GraphLoadError('http', `${url} returned HTTP ${response.status}.`);
  // A missing file in the Vite dev server comes back as index.html with status 200.
  if (!response.headers.get('content-type')?.includes('json')) {
    throw new GraphLoadError('http', `${url} did not return JSON. Run "npm run data:sync".`);
  }
  let json: unknown;
  try {
    json = await response.json();
  } catch (err) {
    throw new GraphLoadError('parse', `${url} is not valid JSON.`, { cause: err });
  }
  return parseSetsFile(json);
}

/**
 * One request per session, shared by every caller. A caller's `signal` only stops that caller
 * waiting (closing a panel mustn't cancel the download for the next one). A failure is not
 * cached, so Retry fetches again.
 */
export function createSetsSource(
  url: string,
  fetchFn: Fetch = (input, init) => fetch(input, init),
): SetsSource {
  let pending: Promise<SetsFile> | null = null;
  return {
    load(signal) {
      if (pending === null) {
        pending = fetchSets(url, fetchFn);
        pending.catch(() => {
          pending = null;
        });
      }
      const shared = pending;
      return new Promise<SetsFile>((resolve, reject) => {
        if (signal.aborted) return reject(signal.reason);
        const abort = () => reject(signal.reason);
        signal.addEventListener('abort', abort, { once: true });
        shared.then(resolve, reject).finally(() => signal.removeEventListener('abort', abort));
      });
    },
  };
}
