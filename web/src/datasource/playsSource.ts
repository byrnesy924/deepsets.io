// Where plays come from. `PlaysSource` is the seam (like GraphSource): the API one fetches;
// the mock (mockPlays.ts) makes up clearly-labelled sample rows for development and tests.
import * as v from 'valibot';
import { GraphLoadError } from './errors';
import { type EdgePlays, type EdgeRef, batchPlaysSchema, edgePlaysSchema } from './playsContract';

export const PAGE_SIZE = 50;
export const BATCH_MAX_EDGES = 50;
export const BATCH_PAGE_SIZE = 20;

export type PlaysSource = {
  /** True for made-up data, so the UI can say so. */
  mocked: boolean;
  load(edge: EdgeRef, cursor: string | null, signal: AbortSignal): Promise<EdgePlays>;
  loadBatch(edges: EdgeRef[], signal: AbortSignal): Promise<EdgePlays[]>;
};

async function request<T>(
  url: string,
  init: RequestInit,
  schema: v.GenericSchema<unknown, T>,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, init);
  } catch (err) {
    if (init.signal?.aborted) throw err;
    throw new GraphLoadError('network', "Couldn't reach the server.", { cause: err });
  }
  if (!response.ok) {
    throw new GraphLoadError(
      'http',
      response.status === 404
        ? 'This link changed in a newer map. Reload the page.'
        : `The server answered ${response.status}.`,
    );
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch (err) {
    throw new GraphLoadError('parse', "The server's answer wasn't JSON.", { cause: err });
  }
  const result = v.safeParse(schema, body);
  if (!result.success) {
    throw new GraphLoadError('schema', "The server's answer had an unexpected shape.");
  }
  return result.output;
}

/** `baseUrl` ends in /api/v1. `graphVersion`: the loaded map, so counts match its weights. */
export function createApiPlaysSource(baseUrl: string, graphVersion: string): PlaysSource {
  const base = baseUrl.replace(/\/$/, '');
  return {
    mocked: false,
    load(edge, cursor, signal) {
      const query = new URLSearchParams({ ...edge, graphVersion, limit: String(PAGE_SIZE) });
      if (cursor !== null) query.set('cursor', cursor);
      return request(`${base}/edges/plays?${query}`, { signal }, edgePlaysSchema);
    },
    async loadBatch(edges, signal) {
      const body = await request(
        `${base}/edges/plays:batch`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            graphVersion,
            edges: edges.slice(0, BATCH_MAX_EDGES),
            limit: BATCH_PAGE_SIZE,
          }),
          signal,
        },
        batchPlaysSchema,
      );
      return body.results;
    },
  };
}
