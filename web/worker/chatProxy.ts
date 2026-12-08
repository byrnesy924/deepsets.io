/**
 * /api/v1/* → the chat Lambda's Function URL (backend build plan 4.8; contract 6.6 #9).
 *
 *   browser ── POST /api/v1/chat ──► Worker ── + X-Origin-Secret, + X-Client-IP ──► Lambda
 *           ◄────────── the response body, streamed through untouched ◄──────────────
 *
 * Same origin as the site, so the browser needs no CORS and the CSP's `connect-src 'self'` is
 * enough. Only this Worker knows the Lambda's address and the shared secret (both Worker
 * secrets: `wrangler secret put CHAT_ORIGIN` / `CHAT_ORIGIN_SECRET`), so direct calls to the
 * Lambda are refused there with 403.
 *
 * Checks that need no Lambda run here first (method, path, size), so junk never costs an
 * invocation. The response is never cached, and its body is a stream: when the visitor
 * disconnects, the runtime cancels it, which closes the connection to the Lambda.
 */
import { productionHeaders } from '../security/securityHeaders';

export const API_PATHS = new Set(['/api/v1/chat', '/api/v1/chat/feedback']);
export const MAX_BODY_BYTES = 64_000; // the Lambda's own limit; refuse bigger ones here
/** Request headers passed to the Lambda; nothing else (no cookies, no client-set secrets). */
const FORWARD_REQUEST = ['content-type', 'accept'];
/** Response headers passed back to the browser. */
const FORWARD_RESPONSE = ['content-type', 'cache-control', 'retry-after'];

export type ChatConfig = { origin: string; secret: string };
export type Fetch = (input: Request) => Promise<Response>;

/** A contract error (6.4) produced by the Worker itself. */
function apiError(status: number, code: string, message: string, extra: HeadersInit = {}) {
  return new Response(JSON.stringify({ error: { code, message } }), {
    status,
    headers: {
      ...productionHeaders,
      'Content-Type': 'application/json',
      'Cache-Control': 'no-store',
      ...extra,
    },
  });
}

/** GET /api/v1/healthz → the Lambda's /healthz: is the chat back end up? (no model, no quota) */
export const HEALTH_PATH = '/api/v1/healthz';

async function health(config: ChatConfig, upstreamFetch: Fetch): Promise<Response> {
  const headers = { ...productionHeaders, 'Cache-Control': 'no-store' };
  try {
    const upstream = await upstreamFetch(
      new Request(new URL('/healthz', config.origin), {
        headers: { 'X-Origin-Secret': config.secret },
      }),
    );
    return new Response(upstream.body, {
      status: upstream.status,
      headers: { ...headers, 'Content-Type': 'application/json' },
    });
  } catch (error) {
    console.error('chat proxy: health check failed:', String(error));
    return apiError(502, 'upstream', "The chat service didn't answer.");
  }
}

export async function proxyChat(
  request: Request,
  config: ChatConfig,
  upstreamFetch: Fetch,
): Promise<Response> {
  const url = new URL(request.url);
  if (url.pathname === HEALTH_PATH && request.method === 'GET') {
    if (!config.origin) return apiError(502, 'upstream', 'Chat is not configured.');
    return health(config, upstreamFetch);
  }
  if (!API_PATHS.has(url.pathname)) return apiError(404, 'bad_request', 'Not found.');
  if (request.method !== 'POST') {
    return apiError(405, 'bad_request', 'Method not allowed.', { Allow: 'POST' });
  }
  if (!config.origin || !config.secret) {
    return apiError(502, 'upstream', 'Chat is not configured.'); // a missing Worker secret
  }
  const declared = Number(request.headers.get('content-length') ?? 0);
  if (declared > MAX_BODY_BYTES) return apiError(413, 'too_long', 'That message is too long.');
  const body = await request.arrayBuffer(); // small: read it, so the size check can't be lied to
  if (body.byteLength > MAX_BODY_BYTES) {
    return apiError(413, 'too_long', 'That message is too long.');
  }

  const headers = new Headers();
  for (const name of FORWARD_REQUEST) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  headers.set('X-Origin-Secret', config.secret);
  // Set by Cloudflare for the visitor's connection; the browser can't forge it.
  headers.set('X-Client-IP', request.headers.get('cf-connecting-ip') ?? '');

  let upstream: Response;
  try {
    upstream = await upstreamFetch(
      new Request(new URL(url.pathname, config.origin), { method: 'POST', headers, body }),
    );
  } catch (error) {
    // Visible in `npx wrangler tail` and the dashboard's Worker logs. Names the target host so a
    // bad CHAT_ORIGIN is obvious; never the secret.
    let target = '(unparseable CHAT_ORIGIN)';
    try {
      target = new URL(config.origin).host;
    } catch {
      // keep the placeholder
    }
    console.error(`chat proxy: request to ${target} failed:`, String(error));
    return apiError(502, 'upstream', "The chat service didn't answer.");
  }

  const out = new Headers(productionHeaders);
  for (const name of FORWARD_RESPONSE) {
    const value = upstream.headers.get(name);
    if (value !== null) out.set(name, value);
  }
  if (!out.has('cache-control')) out.set('Cache-Control', 'no-store');
  // The body is passed on as a stream: each SSE event reaches the browser as the Lambda sends it.
  return new Response(upstream.body, { status: upstream.status, headers: out });
}
