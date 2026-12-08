/**
 * The songs behind a link (contract part 5, "Edge plays"):
 *
 *   GET  /api/v1/edges/plays?graphVersion=&type=&source=&target=&limit=&cursor=
 *   POST /api/v1/edges/plays:batch   { graphVersion, edges: [{type, source, target}], limit }
 *
 * Reads R2 only: src/publish_graph.py puts each graph version's plays in up to 256 shard files,
 * plays/v1/<graphVersion>/<shard>.json (built by src/web_plays.py), so a request parses a few KB.
 * A version's files never change, so shards are cached at the edge and answers by the browser.
 */
import { productionHeaders } from '../security/securityHeaders';
import type { EdgeCache, GraphBucket } from './index';

export const PLAYS_PATH_PREFIX = '/api/v1/edges/';
const SINGLE_PATH = `${PLAYS_PATH_PREFIX}plays`;
const BATCH_PATH = `${PLAYS_PATH_PREFIX}plays:batch`;
const IMMUTABLE = 'public, max-age=31536000, immutable';

const EDGE_TYPES = new Set(['played', 'remixed', 'collab', 'b2b']);
const VERSION = /^\d{8}T\d{6}Z-[0-9a-f]{8}$/; // goes into an R2 key, so strictly this shape
const MAX_NAME = 200;
const MAX_LIMIT = 100;
const DEFAULT_LIMIT = 50;
const BATCH_MAX_EDGES = 50;
const BATCH_DEFAULT_LIMIT = 20;
const MAX_BODY_BYTES = 64_000;

type Edge = { type: string; source: string; target: string };
type Shard = Record<string, unknown[]>;
type LoadShard = (name: string) => Promise<Shard | null>;

class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}
const bad = (message: string) => new ApiError(400, 'bad_request', message);

function json(body: unknown, status: number, extra: Record<string, string>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...productionHeaders, 'Content-Type': 'application/json', ...extra },
  });
}

function parseVersion(value: unknown): string {
  if (typeof value !== 'string' || !VERSION.test(value)) throw bad('Unknown graphVersion.');
  return value;
}

function parseEdge(value: unknown): Edge {
  const { type, source, target } = (value ?? {}) as Record<string, unknown>;
  const name = (n: unknown): n is string =>
    typeof n === 'string' && n.length > 0 && n.length <= MAX_NAME;
  if (typeof type !== 'string' || !EDGE_TYPES.has(type) || !name(source) || !name(target)) {
    throw bad('An edge needs a type, a source and a target.');
  }
  return { type, source, target };
}

function parseLimit(value: unknown, fallback: number): number {
  if (value === null || value === undefined) return fallback;
  const limit = Number(value);
  if (!Number.isInteger(limit) || limit < 1) throw bad('limit must be a positive whole number.');
  return Math.min(limit, MAX_LIMIT);
}

/** Must match `shard_of` in src/web_plays.py. */
export async function shardOf(key: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(key));
  const [first = 0] = new Uint8Array(digest);
  return first.toString(16).padStart(2, '0');
}

/** Shards of one version, from the edge cache or R2; each read at most once per request. */
function shardLoader(
  origin: string,
  version: string,
  bucket: GraphBucket,
  cache: EdgeCache,
  waitUntil: (promise: Promise<unknown>) => void,
): LoadShard {
  const loaded = new Map<string, Promise<Shard | null>>();
  const load = async (name: string): Promise<Shard | null> => {
    // An internal cache key, not a public URL.
    const cacheKey = new Request(`${origin}/_plays/${version}/${name}.json`);
    const cached = await cache.match(cacheKey);
    if (cached) return (await cached.json()) as Shard;
    const object = await bucket.get(`plays/v1/${version}/${name}.json`);
    if (!object) return null;
    const text = await new Response(object.body).text();
    const copy = new Response(text, { headers: { 'Cache-Control': IMMUTABLE } });
    waitUntil(cache.put(cacheKey, copy));
    return JSON.parse(text) as Shard;
  };
  return (name) => {
    const pending = loaded.get(name) ?? load(name);
    loaded.set(name, pending);
    return pending;
  };
}

async function page(
  load: LoadShard,
  graphVersion: string,
  edge: Edge,
  offset: number,
  limit: number,
) {
  const key = `${edge.type}\t${edge.source}\t${edge.target}`;
  const plays = (await load(await shardOf(key)))?.[key];
  if (!Array.isArray(plays)) {
    throw new ApiError(404, 'not_found', 'That link is not in this version of the map.');
  }
  const end = offset + limit;
  return {
    graphVersion,
    edge,
    total: plays.length,
    plays: plays.slice(offset, end),
    nextCursor: end < plays.length ? String(end) : null,
  };
}

export async function servePlays(
  request: Request,
  bucket: GraphBucket,
  cache: EdgeCache,
  waitUntil: (promise: Promise<unknown>) => void,
): Promise<Response> {
  const url = new URL(request.url);
  const loader = (version: string) => shardLoader(url.origin, version, bucket, cache, waitUntil);
  try {
    if (url.pathname === SINGLE_PATH) {
      if (request.method !== 'GET') throw new ApiError(405, 'bad_request', 'Method not allowed.');
      const query = url.searchParams;
      const version = parseVersion(query.get('graphVersion'));
      const edge = parseEdge(Object.fromEntries(query));
      const limit = parseLimit(query.get('limit'), DEFAULT_LIMIT);
      const cursor = query.get('cursor') ?? '0';
      if (!/^\d{1,7}$/.test(cursor)) throw bad('Unknown cursor.');

      const body = await page(loader(version), version, edge, Number(cursor), limit);
      // The URL names the version and the page, and neither ever changes: they make the ETag.
      const etag = `"${version}-${cursor}-${limit}"`;
      const headers = { 'Cache-Control': IMMUTABLE, ETag: etag };
      if (request.headers.get('If-None-Match') === etag) {
        return new Response(null, { status: 304, headers: { ...productionHeaders, ...headers } });
      }
      return json(body, 200, headers);
    }

    if (url.pathname === BATCH_PATH) {
      if (request.method !== 'POST') throw new ApiError(405, 'bad_request', 'Method not allowed.');
      const text = await request.text();
      if (text.length > MAX_BODY_BYTES) throw new ApiError(413, 'too_long', 'Request too large.');
      let body: Record<string, unknown>;
      try {
        body = (JSON.parse(text) ?? {}) as Record<string, unknown>;
      } catch {
        throw bad('The body is not valid JSON.');
      }
      const version = parseVersion(body.graphVersion);
      const { edges } = body;
      if (!Array.isArray(edges) || edges.length < 1 || edges.length > BATCH_MAX_EDGES) {
        throw bad(`edges must be a list of 1-${BATCH_MAX_EDGES} edges.`);
      }
      const limit = parseLimit(body.limit, BATCH_DEFAULT_LIMIT);
      const load = loader(version);
      const [first, ...rest] = edges.map(parseEdge) as [Edge, ...Edge[]];
      // The first link on its own: a made-up version or link then costs one R2 read, not 50
      // (misses aren't cached).
      const head = await page(load, version, first, 0, limit);
      const tail = await Promise.all(rest.map((edge) => page(load, version, edge, 0, limit)));
      const results = [head, ...tail];
      return json({ results }, 200, { 'Cache-Control': 'no-store' });
    }

    throw new ApiError(404, 'not_found', 'Not found.');
  } catch (err) {
    const error =
      err instanceof ApiError ? err : new ApiError(500, 'internal', 'Something went wrong.');
    if (error !== err) console.error('plays:', String(err));
    return json({ error: { code: error.code, message: error.message } }, error.status, {
      'Cache-Control': 'no-store',
    });
  }
}
