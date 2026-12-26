import { describe, expect, it } from 'vitest';
import { type ChatConfig, MAX_BODY_BYTES, proxyChat } from './chatProxy';

const CONFIG: ChatConfig = { origin: 'https://abc.lambda-url.eu-west-2.on.aws/', secret: 's3cret' };
const SITE = 'https://map.deepsets.io';
const SSE = 'event: meta\ndata: {}\n\nevent: done\ndata: {"stopReason":"end"}\n\n';

/** A fake Lambda: records what it was sent, answers with a canned response. */
function fakeUpstream(response: () => Response = () => sseResponse()) {
  const seen: Request[] = [];
  const fetch = async (request: Request) => {
    seen.push(request);
    return response();
  };
  return { seen, fetch };
}

function sseResponse() {
  return new Response(SSE, {
    headers: {
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache',
      'Set-Cookie': 'x=1', // must not reach the browser
    },
  });
}

function post(path = '/api/v1/chat', init: RequestInit = {}) {
  return new Request(`${SITE}${path}`, {
    method: 'POST',
    body: '{"messages":[]}',
    ...init,
    headers: {
      'Content-Type': 'application/json',
      'CF-Connecting-IP': '203.0.113.7',
      ...init.headers,
    },
  });
}

describe('proxyChat', () => {
  it('forwards the turn with the secret and the visitor IP, and streams the answer back', async () => {
    const upstream = fakeUpstream();
    const response = await proxyChat(post(), CONFIG, upstream.fetch);

    const [sent] = upstream.seen;
    expect(sent?.url).toBe('https://abc.lambda-url.eu-west-2.on.aws/api/v1/chat');
    expect(sent?.headers.get('X-Origin-Secret')).toBe('s3cret');
    expect(sent?.headers.get('X-Client-IP')).toBe('203.0.113.7');
    expect(await sent?.text()).toBe('{"messages":[]}');

    expect(response.status).toBe(200);
    expect(response.headers.get('Content-Type')).toBe('text/event-stream');
    expect(response.headers.get('Cache-Control')).toBe('no-cache');
    expect(response.headers.get('Set-Cookie')).toBeNull();
    expect(response.headers.get('X-Content-Type-Options')).toBe('nosniff');
    expect(await response.text()).toBe(SSE);
  });

  it('replaces a secret or IP the browser tried to send, and drops other headers', async () => {
    const upstream = fakeUpstream();
    await proxyChat(
      post('/api/v1/chat', {
        headers: { 'X-Origin-Secret': 'guess', 'X-Client-IP': '1.1.1.1', Cookie: 'session=1' },
      }),
      CONFIG,
      upstream.fetch,
    );
    const [sent] = upstream.seen;
    expect(sent?.headers.get('X-Origin-Secret')).toBe('s3cret');
    expect(sent?.headers.get('X-Client-IP')).toBe('203.0.113.7');
    expect(sent?.headers.get('Cookie')).toBeNull();
  });

  it('passes the Lambda errors through, Retry-After included', async () => {
    const limited = () =>
      new Response('{"error":{"code":"rate_limited","message":"Too many"}}', {
        status: 429,
        headers: { 'Content-Type': 'application/json', 'Retry-After': '30' },
      });
    const response = await proxyChat(post(), CONFIG, fakeUpstream(limited).fetch);
    expect(response.status).toBe(429);
    expect(response.headers.get('Retry-After')).toBe('30');
  });

  it('feedback goes through too', async () => {
    const upstream = fakeUpstream(() => new Response(null, { status: 204 }));
    const response = await proxyChat(post('/api/v1/chat/feedback'), CONFIG, upstream.fetch);
    expect(response.status).toBe(204);
    expect(upstream.seen[0]?.url).toMatch(/\/api\/v1\/chat\/feedback$/);
  });

  it.each([
    ['an unknown path', post('/api/v1/other'), 404],
    ['a GET', new Request(`${SITE}/api/v1/chat`), 405],
    ['a body over the limit', post('/api/v1/chat', { body: 'x'.repeat(MAX_BODY_BYTES + 1) }), 413],
  ])('refuses %s without calling the Lambda', async (_name, request, status) => {
    const upstream = fakeUpstream();
    const response = await proxyChat(request, CONFIG, upstream.fetch);
    expect(response.status).toBe(status);
    expect(upstream.seen).toHaveLength(0);
    expect(await response.json()).toHaveProperty('error.code');
  });

  it('a Lambda that cannot be reached is a 502 upstream error', async () => {
    const failing = async () => {
      throw new TypeError('network');
    };
    const response = await proxyChat(post(), CONFIG, failing);
    expect(response.status).toBe(502);
    expect(await response.json()).toMatchObject({ error: { code: 'upstream' } });
  });

  it('GET /api/v1/healthz asks the Lambda its /healthz (for the smoke check)', async () => {
    const upstream = fakeUpstream(() => Response.json({ ok: true }));
    const response = await proxyChat(new Request(`${SITE}/api/v1/healthz`), CONFIG, upstream.fetch);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true });
    expect(response.headers.get('Cache-Control')).toBe('no-store');
    expect(upstream.seen[0]?.url).toBe('https://abc.lambda-url.eu-west-2.on.aws/healthz');
    expect(upstream.seen[0]?.method).toBe('GET');
  });

  it('a health check that cannot reach the Lambda is a 502', async () => {
    const failing = async () => {
      throw new TypeError('network');
    };
    const response = await proxyChat(new Request(`${SITE}/api/v1/healthz`), CONFIG, failing);
    expect(response.status).toBe(502);
  });

  it('missing Worker secrets are a 502, not a request without the secret', async () => {
    const upstream = fakeUpstream();
    const response = await proxyChat(post(), { origin: '', secret: '' }, upstream.fetch);
    expect(response.status).toBe(502);
    expect(upstream.seen).toHaveLength(0);
  });
});
