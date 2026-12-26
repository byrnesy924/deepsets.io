import { describe, expect, it } from 'vitest';
import {
  BOM,
  clean,
  type EdgeCache,
  type GraphBucket,
  type GraphObject,
  serveGraph,
} from './index';

describe('clean (Worker secrets)', () => {
  it('drops a byte-order mark and surrounding whitespace', () => {
    expect(clean(`${BOM}abc123\r\n`)).toBe('abc123');
    expect(clean(' https://x.on.aws/ ')).toBe('https://x.on.aws/');
    expect(clean(undefined)).toBe('');
  });
});

const ORIGIN = 'https://map.deepsets.io';
const VERSION_KEY = 'graph/v1/20261130T185627Z-d423a3b3.json';
const IMMUTABLE = 'public, max-age=31536000, immutable';

/** In-memory R2: key -> body, with the metadata publish_graph sets. Counts reads. */
function fakeBucket(files: Record<string, string>) {
  const bucket = {
    reads: 0,
    async get(key: string): Promise<GraphObject | null> {
      bucket.reads += 1;
      const body = files[key];
      if (body === undefined) return null;
      return {
        body: new Blob([body]).stream(),
        httpEtag: '"etag-1"',
        writeHttpMetadata(headers: Headers) {
          headers.set('Content-Type', 'application/json');
          headers.set(
            'Cache-Control',
            key.endsWith('latest.json') ? 'public, max-age=60' : IMMUTABLE,
          );
        },
      };
    },
  };
  return bucket satisfies GraphBucket;
}

/** In-memory edge cache keyed by URL (ignores expiry: the real one honours Cache-Control). */
function fakeCache() {
  const store = new Map<string, Response>();
  return {
    store,
    async match(request: Request) {
      return store.get(request.url)?.clone();
    },
    async put(request: Request, response: Response) {
      store.set(request.url, response);
    },
  } satisfies EdgeCache & { store: Map<string, Response> };
}

async function get(path: string, bucket: GraphBucket, cache: EdgeCache, method = 'GET') {
  const pending: Promise<unknown>[] = [];
  const response = await serveGraph(
    new Request(`${ORIGIN}${path}`, { method }),
    bucket,
    cache,
    (p) => pending.push(p),
  );
  await Promise.all(pending); // let the cache write finish, as the runtime would
  return response;
}

describe('serveGraph', () => {
  it('serves a graph file from R2 with the publisher metadata and security headers', async () => {
    const bucket = fakeBucket({ [VERSION_KEY]: '{"nodes":[]}' });
    const response = await get(`/${VERSION_KEY}`, bucket, fakeCache());

    expect(response.status).toBe(200);
    expect(await response.text()).toBe('{"nodes":[]}');
    expect(response.headers.get('Content-Type')).toBe('application/json');
    expect(response.headers.get('Cache-Control')).toBe(IMMUTABLE);
    expect(response.headers.get('ETag')).toBe('"etag-1"');
    expect(response.headers.get('X-Graph-Cache')).toBe('MISS');
    expect(response.headers.get('X-Content-Type-Options')).toBe('nosniff');
    expect(response.headers.get('X-Robots-Tag')).toBe('noindex, nofollow');
    expect(response.headers.get('Strict-Transport-Security')).toContain('max-age=');
  });

  it('reads R2 once, then answers from the edge cache', async () => {
    const bucket = fakeBucket({ 'graph/v1/latest.json': '{"graphVersion":"x"}' });
    const cache = fakeCache();

    await get('/graph/v1/latest.json', bucket, cache);
    const second = await get('/graph/v1/latest.json', bucket, cache);

    expect(bucket.reads).toBe(1);
    expect(await second.text()).toBe('{"graphVersion":"x"}');
    expect(second.headers.get('X-Graph-Cache')).toBe('HIT');
    expect(second.headers.get('Cache-Control')).toBe('public, max-age=60');
  });

  it('ignores query strings, so they cannot force R2 reads', async () => {
    const bucket = fakeBucket({ 'graph/v1/latest.json': '{}' });
    const cache = fakeCache();

    await get('/graph/v1/latest.json?a=1', bucket, cache);
    await get('/graph/v1/latest.json?a=2', bucket, cache);

    expect(bucket.reads).toBe(1);
    expect([...cache.store.keys()]).toEqual([`${ORIGIN}/graph/v1/latest.json`]);
  });

  it('answers HEAD with headers and no body', async () => {
    const bucket = fakeBucket({ [VERSION_KEY]: '{"nodes":[]}' });
    const response = await get(`/${VERSION_KEY}`, bucket, fakeCache(), 'HEAD');

    expect(response.status).toBe(200);
    expect(response.headers.get('Cache-Control')).toBe(IMMUTABLE);
    expect(await response.text()).toBe('');
  });

  it("serves a version's artist sets file next to it", async () => {
    const key = VERSION_KEY.replace(/\.json$/, '.sets.json');
    const response = await get(`/${key}`, fakeBucket({ [key]: '{"sets":[]}' }), fakeCache());

    expect(response.status).toBe(200);
    expect(await response.text()).toBe('{"sets":[]}');
  });

  it('returns a briefly cached 404 for a missing version', async () => {
    const response = await get(
      '/graph/v1/20990101T000000Z-00000000.json',
      fakeBucket({}),
      fakeCache(),
    );

    expect(response.status).toBe(404);
    expect(response.headers.get('Cache-Control')).toBe('public, max-age=10');
  });

  it.each([
    '/graph/',
    '/graph/v1/',
    '/graph/v1/../secret.json',
    '/graph/v2/latest.json',
    '/graph/v1/a/b.json',
    '/graph/v1/x.plays.json',
    '/graph/v1/x.sets.sets.json',
  ])('never reads R2 for a path outside graph/v1/<name>.json: %s', async (path) => {
    const bucket = fakeBucket({});
    const response = await get(path, bucket, fakeCache());

    expect(response.status).toBe(404);
    expect(bucket.reads).toBe(0);
  });

  it('refuses writes', async () => {
    const bucket = fakeBucket({});
    const response = await get('/graph/v1/latest.json', bucket, fakeCache(), 'POST');

    expect(response.status).toBe(405);
    expect(response.headers.get('Allow')).toBe('GET, HEAD');
    expect(bucket.reads).toBe(0);
  });
});
