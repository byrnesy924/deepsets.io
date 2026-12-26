import { describe, expect, it } from 'vitest';
import { samplePayload } from '../testing/sampleGraph';
import { GraphLoadError } from './errors';
import { createStaticFileSource } from './staticFileSource';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

async function loadWith(respond: () => Promise<Response>) {
  const source = createStaticFileSource('/data/graph.v1.json', respond);
  return source.load(new AbortController().signal);
}

async function errorKind(respond: () => Promise<Response>) {
  const err: unknown = await loadWith(respond).catch((e: unknown) => e);
  expect(err).toBeInstanceOf(GraphLoadError);
  return (err as GraphLoadError).kind;
}

describe('createStaticFileSource', () => {
  it('returns the validated payload and where it was read from', async () => {
    await expect(loadWith(async () => json(samplePayload()))).resolves.toEqual({
      ...samplePayload(),
      sourceUrl: 'http://localhost/data/graph.v1.json',
    });
  });

  it('maps each failure to a kind', async () => {
    expect(await errorKind(() => Promise.reject(new TypeError('Failed to fetch')))).toBe('network');
    expect(await errorKind(async () => json({}, 404))).toBe('http');
    expect(
      await errorKind(
        async () => new Response('<!doctype html>', { headers: { 'content-type': 'text/html' } }),
      ),
    ).toBe('http');
    expect(
      await errorKind(
        async () => new Response('{oops', { headers: { 'content-type': 'application/json' } }),
      ),
    ).toBe('parse');
    expect(await errorKind(async () => json({ schemaVersion: 99 }))).toBe('version');
  });

  describe('following latest.json (contract part 2)', () => {
    const graph = samplePayload(); // graphVersion 20261121T000000Z-0123abcd
    const pointer = {
      graphVersion: graph.graphVersion,
      url: `${graph.graphVersion}.json`,
      sha256: 'x',
    };

    function serve(files: Record<string, unknown>) {
      const requested: string[] = [];
      const fetchFn = async (input: string) => {
        requested.push(input);
        const path = new URL(input, 'http://localhost/').pathname;
        return path in files ? json(files[path]) : json({}, 404);
      };
      return { fetchFn, requested };
    }

    it('resolves url relative to the pointer, under any prefix', async () => {
      const { fetchFn, requested } = serve({
        '/site/graph/v1/latest.json': pointer,
        [`/site/graph/v1/${graph.graphVersion}.json`]: graph,
      });
      const source = createStaticFileSource('/site/graph/v1/latest.json', fetchFn);
      await expect(source.load(new AbortController().signal)).resolves.toEqual({
        ...graph,
        // The graph file itself, not the pointer: the artist sets sit next to it.
        sourceUrl: `http://localhost/site/graph/v1/${graph.graphVersion}.json`,
      });
      expect(requested.map((u) => new URL(u, 'http://localhost/').pathname)).toEqual([
        '/site/graph/v1/latest.json',
        `/site/graph/v1/${graph.graphVersion}.json`,
      ]);
    });

    it('rejects a graph that is not the version the pointer names', async () => {
      const { fetchFn } = serve({
        '/graph/v1/latest.json': { ...pointer, graphVersion: '20261201T000000Z-ffffffff' },
        [`/graph/v1/${graph.graphVersion}.json`]: graph,
      });
      const source = createStaticFileSource('/graph/v1/latest.json', fetchFn);
      const err: unknown = await source.load(new AbortController().signal).catch((e) => e);
      expect((err as GraphLoadError).kind).toBe('schema');
    });

    it('reports an invalid pointer and a missing graph file', async () => {
      expect(await errorKind(async () => json({ url: '' }))).toBe('schema');
      const { fetchFn } = serve({ '/graph/v1/latest.json': pointer }); // graph file missing
      const source = createStaticFileSource('/graph/v1/latest.json', fetchFn);
      const err: unknown = await source.load(new AbortController().signal).catch((e) => e);
      expect((err as GraphLoadError).kind).toBe('http');
    });
  });

  it('rethrows the abort itself rather than reporting a network error', async () => {
    const controller = new AbortController();
    controller.abort();
    const source = createStaticFileSource('/x', () =>
      Promise.reject(new DOMException('Aborted', 'AbortError')),
    );
    const err: unknown = await source.load(controller.signal).catch((e: unknown) => e);
    expect(err).not.toBeInstanceOf(GraphLoadError);
  });
});
