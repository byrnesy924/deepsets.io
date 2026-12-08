import * as v from 'valibot';
import { describe, expect, it } from 'vitest';
import sample from '../../docs/contract/plays.v1.sample.json';
import { batchPlaysSchema, edgePlaysSchema } from '../src/datasource/playsContract';
import type { EdgeCache, GraphBucket } from './index';
import { servePlays } from './plays';

const SITE = 'https://map.deepsets.io';
const VERSION = '20261208T100000Z-0123abcd';

/** R2 holding the shards the Python exporter wrote (the shared sample). */
function fakeBucket() {
  const files = new Map(
    Object.entries(sample).map(([shard, edges]) => [
      `plays/v1/${VERSION}/${shard}.json`,
      JSON.stringify(edges),
    ]),
  );
  const bucket = {
    reads: 0,
    async get(key: string) {
      bucket.reads += 1;
      const body = files.get(key);
      if (body === undefined) return null;
      return { body: new Blob([body]).stream(), httpEtag: '"x"', writeHttpMetadata() {} };
    },
  };
  return bucket satisfies GraphBucket;
}

function fakeCache(): EdgeCache {
  const store = new Map<string, Response>();
  return {
    match: async (request) => store.get(request.url)?.clone(),
    put: async (request, response) => void store.set(request.url, response),
  };
}

const EDGES = Object.values(sample as Record<string, Record<string, unknown[]>>).flatMap((shard) =>
  Object.entries(shard).map(([key, plays]) => {
    const [type, source, target] = key.split('\t') as [string, string, string];
    return { type, source, target, plays };
  }),
);
const PLAYED = { type: 'played', source: 'Ben UFO', target: 'Joy Orbison' };

async function call(request: Request, bucket = fakeBucket(), cache = fakeCache()) {
  const pending: Promise<unknown>[] = [];
  const response = await servePlays(request, bucket, cache, (p) => pending.push(p));
  await Promise.all(pending);
  return response;
}

function get(params: Record<string, string>, headers?: HeadersInit) {
  const query = new URLSearchParams({ graphVersion: VERSION, ...params });
  return new Request(`${SITE}/api/v1/edges/plays?${query}`, { headers });
}

function batch(body: unknown) {
  return new Request(`${SITE}/api/v1/edges/plays:batch`, {
    method: 'POST',
    body: typeof body === 'string' ? body : JSON.stringify(body),
  });
}

describe('servePlays', () => {
  it('finds every edge the exporter wrote, accents included', async () => {
    for (const { type, source, target, plays } of EDGES) {
      const response = await call(get({ type, source, target }));
      expect(response.status).toBe(200);
      const body = v.parse(edgePlaysSchema, await response.json());
      expect(body.total).toBe(plays.length);
    }
  });

  it('pages with a cursor, and each page is immutable', async () => {
    const first = await call(get({ ...PLAYED, limit: '2' }));
    expect(first.headers.get('Cache-Control')).toContain('immutable');
    const one = v.parse(edgePlaysSchema, await first.json());
    expect([one.total, one.plays.length, one.nextCursor]).toEqual([3, 2, '2']);

    const two = v.parse(
      edgePlaysSchema,
      await (await call(get({ ...PLAYED, limit: '2', cursor: '2' }))).json(),
    );
    expect([two.plays.length, two.nextCursor]).toEqual([1, null]);
  });

  it('answers 304 to a matching ETag', async () => {
    const etag = (await call(get(PLAYED))).headers.get('ETag') ?? '';
    expect(etag).not.toBe('');
    expect((await call(get(PLAYED, { 'If-None-Match': etag }))).status).toBe(304);
  });

  it('reads a shard from R2 once, then from the edge cache', async () => {
    const bucket = fakeBucket();
    const cache = fakeCache();
    await call(get(PLAYED), bucket, cache);
    await call(get({ ...PLAYED, limit: '1' }), bucket, cache);
    expect(bucket.reads).toBe(1);
  });

  it('answers a batch in request order', async () => {
    const edges = EDGES.slice(0, 3).map(({ type, source, target }) => ({ type, source, target }));
    const response = await call(batch({ graphVersion: VERSION, edges, limit: 1 }));
    const { results } = v.parse(batchPlaysSchema, await response.json());
    expect(results.map((r) => r.edge)).toEqual(edges);
    expect(results.every((r) => r.plays.length === 1)).toBe(true);
  });

  it('reads R2 once for a batch naming an unpublished version', async () => {
    const bucket = fakeBucket();
    const edges = EDGES.map(({ type, source, target }) => ({ type, source, target }));
    const graphVersion = '20990101T000000Z-00000000';
    const response = await call(batch({ graphVersion, edges }), bucket);
    expect(response.status).toBe(404);
    expect(bucket.reads).toBe(1);
  });

  it.each([
    ['an edge not in the map', get({ ...PLAYED, target: 'Nobody' }), 404],
    ['an unpublished version', get({ ...PLAYED, graphVersion: '20990101T000000Z-00000000' }), 404],
    ['a version that is a path', get({ ...PLAYED, graphVersion: '../../graph' }), 400],
    ['an unknown edge type', get({ ...PLAYED, type: 'liked' }), 400],
    ['a bad cursor', get({ ...PLAYED, cursor: '-1' }), 400],
    ['too many edges', batch({ graphVersion: VERSION, edges: Array(51).fill(PLAYED) }), 400],
    ['a body that is not JSON', batch('nope'), 400],
    ['another path', new Request(`${SITE}/api/v1/edges/other`), 404],
  ])('refuses %s', async (_name, request, status) => {
    const response = await call(request);
    expect(response.status).toBe(status);
    expect(await response.json()).toHaveProperty('error.code');
  });
});
