/**
 * The Cloudflare Worker behind https://map.deepsets.io.
 *
 *   /graph/*      this code: read the file from R2 (the GRAPH binding), cached at the edge
 *   /api/v1/edges/*  this code: the songs behind a link, read from R2 (plays.ts)
 *   /api/*        this code: pass the chat through to the Lambda (chatProxy.ts)
 *   everything    Cloudflare's static-asset handler serves dist/ directly; this code doesn't
 *   else          run at all (wrangler.jsonc: run_worker_first), so those requests are free
 *
 * src/publish_graph.py writes graph/v1/<graphVersion>.json (immutable, 1 year) and then
 * graph/v1/latest.json (60 s), each with its Content-Type and Cache-Control; R2 keeps them as
 * object metadata and we pass them through.
 */
import { productionHeaders } from '../security/securityHeaders';
import { proxyChat } from './chatProxy';
import { PLAYS_PATH_PREFIX, servePlays } from './plays';

// Only the parts of Cloudflare's runtime this file uses (ports): the tests pass fakes.
export interface GraphObject {
  body: ReadableStream;
  httpEtag: string;
  writeHttpMetadata(headers: Headers): void;
}
export interface GraphBucket {
  get(key: string): Promise<GraphObject | null>;
}
export interface EdgeCache {
  match(request: Request): Promise<Response | undefined>;
  put(request: Request, response: Response): Promise<void>;
}
interface Env {
  ASSETS: { fetch(request: Request): Promise<Response> };
  GRAPH: GraphBucket;
  CHAT_ORIGIN?: string; // Worker secret: the Lambda Function URL
  CHAT_ORIGIN_SECRET?: string; // Worker secret: shared with the Lambda (SSM)
}
interface Context {
  waitUntil(promise: Promise<unknown>): void;
}

/** graph/v1/latest.json, graph/v1/<graphVersion>.json and its artist sets,
 * graph/v1/<graphVersion>.sets.json; nothing else is ever read from R2. */
const GRAPH_PATH = /^\/graph\/v1\/[A-Za-z0-9-]+(\.sets)?\.json$/;
const NOT_FOUND_CACHE = 'public, max-age=10'; // brief: a version may be published any moment
/** HIT or MISS: lets `curl -I` show whether R2 was read (Cloudflare's own header isn't set here). */
export const CACHE_HEADER = 'X-Graph-Cache';

export async function serveGraph(
  request: Request,
  bucket: GraphBucket,
  cache: EdgeCache,
  waitUntil: (promise: Promise<unknown>) => void,
): Promise<Response> {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return plain(405, 'Method not allowed', { Allow: 'GET, HEAD' });
  }
  const url = new URL(request.url);
  if (!GRAPH_PATH.test(url.pathname)) return plain(404, 'Not found');

  // Cache by path only: `?x=1`, `?x=2`... must not each miss the cache and read R2 (cost).
  const cacheKey = new Request(`${url.origin}${url.pathname}`, { method: 'GET' });
  const cached = await cache.match(cacheKey);
  if (cached) {
    const hit = new Response(cached.body, cached);
    hit.headers.set(CACHE_HEADER, 'HIT'); // served from this data centre's cache, no R2 read
    return forMethod(request, hit);
  }

  const object = await bucket.get(url.pathname.slice(1)); // key without the leading "/"
  if (!object) return plain(404, 'Not found', { 'Cache-Control': NOT_FOUND_CACHE });

  const headers = new Headers(productionHeaders);
  object.writeHttpMetadata(headers); // Content-Type, Cache-Control from the publisher
  headers.set('ETag', object.httpEtag);
  headers.set(CACHE_HEADER, 'MISS'); // read from R2
  const response = new Response(object.body, { headers });
  // Store a copy after responding; the edge keeps it as long as its Cache-Control allows.
  waitUntil(cache.put(cacheKey, response.clone()));
  return forMethod(request, response);
}

function forMethod(request: Request, response: Response): Response {
  return request.method === 'HEAD' ? new Response(null, response) : response;
}

function plain(status: number, body: string, extra: Record<string, string> = {}): Response {
  return new Response(body, {
    status,
    headers: { ...productionHeaders, 'Content-Type': 'text/plain; charset=utf-8', ...extra },
  });
}

/**
 * A secret as set, minus a leading byte-order mark and surrounding whitespace. Neither ever
 * belongs in a secret, but both sneak in through shell pipes (Windows PowerShell 5.1 prefixes
 * piped text with a UTF-8 BOM: docs/pipeline_map.md, section E).
 */
export const BOM = String.fromCharCode(0xfeff); // by code: a literal BOM in source is invisible

export function clean(value: string | undefined): string {
  const text = value ?? '';
  return (text.startsWith(BOM) ? text.slice(1) : text).trim();
}

/** `caches.default` is the data centre's shared cache; it exists only on Cloudflare. */
function edgeCache(): EdgeCache {
  return (globalThis as unknown as { caches: { default: EdgeCache } }).caches.default;
}

export default {
  async fetch(request: Request, env: Env, ctx: Context): Promise<Response> {
    const { pathname } = new URL(request.url);
    if (pathname.startsWith('/graph/')) {
      return serveGraph(request, env.GRAPH, edgeCache(), (p) => ctx.waitUntil(p));
    }
    if (pathname.startsWith(PLAYS_PATH_PREFIX)) {
      return servePlays(request, env.GRAPH, edgeCache(), (p) => ctx.waitUntil(p));
    }
    if (pathname.startsWith('/api/')) {
      const config = { origin: clean(env.CHAT_ORIGIN), secret: clean(env.CHAT_ORIGIN_SECRET) };
      return proxyChat(request, config, (upstream) => fetch(upstream));
    }
    return env.ASSETS.fetch(request); // safety net; run_worker_first keeps assets off this path
  },
};
