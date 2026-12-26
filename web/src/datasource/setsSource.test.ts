import { describe, expect, it, vi } from 'vitest';
import exporterSample from '../../../docs/contract/sets.v1.sample.json';
import { formatDuration } from '../components/ArtistSets';
import { GraphLoadError } from './errors';
import { createSetsSource, setsUrlFor } from './setsSource';

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });

describe('setsUrlFor', () => {
  it.each([
    ['http://localhost/data/graph.v1.json', 'http://localhost/data/graph.v1.sets.json'],
    [
      'https://map.deepsets.io/graph/v1/20261130T185627Z-d423a3b3.json',
      'https://map.deepsets.io/graph/v1/20261130T185627Z-d423a3b3.sets.json',
    ],
    ['http://localhost/data/graph.v1.json?x=1', 'http://localhost/data/graph.v1.sets.json'],
  ])('%s -> %s', (graph, sets) => {
    expect(setsUrlFor(graph)).toBe(sets);
  });
});

describe('createSetsSource', () => {
  it('downloads once for every artist', async () => {
    const fetchFn = vi.fn(async () => json(exporterSample));
    const source = createSetsSource('http://x/s.json', fetchFn);
    const signal = new AbortController().signal;

    const [a, b] = await Promise.all([source.load(signal), source.load(signal)]);
    await source.load(signal);

    expect(a).toBe(b);
    expect(fetchFn).toHaveBeenCalledTimes(1);
  });

  it("a closed panel stops waiting without cancelling the next panel's download", async () => {
    let finish: (r: Response) => void = () => {};
    const fetchFn = vi.fn(() => new Promise<Response>((resolve) => (finish = resolve)));
    const source = createSetsSource('http://x/s.json', fetchFn);
    const first = new AbortController();

    const closed = source.load(first.signal);
    const next = source.load(new AbortController().signal);
    first.abort();
    finish(json(exporterSample));

    await expect(closed).rejects.toBeDefined();
    await expect(next).resolves.toHaveProperty('sets');
    expect(fetchFn).toHaveBeenCalledTimes(1);
  });

  it('does not keep a failure, so Retry downloads again', async () => {
    const fetchFn = vi
      .fn<() => Promise<Response>>()
      .mockResolvedValueOnce(new Response('boom', { status: 500 }))
      .mockResolvedValueOnce(json(exporterSample));
    const source = createSetsSource('http://x/s.json', fetchFn);
    const signal = new AbortController().signal;

    await expect(source.load(signal)).rejects.toBeInstanceOf(GraphLoadError);
    await expect(source.load(signal)).resolves.toHaveProperty('sets');
  });

  it('reports the dev server answering with the page instead of the file', async () => {
    const page = new Response('<html>', { headers: { 'Content-Type': 'text/html' } });
    const source = createSetsSource('http://x/s.json', async () => page);
    await expect(source.load(new AbortController().signal)).rejects.toMatchObject({
      kind: 'http',
    });
  });
});

describe('formatDuration', () => {
  it.each([
    [undefined, ''],
    [3486, '58 min'],
    [3618, '1 h'],
    [4386, '1 h 13 min'],
  ])('%s s -> %s', (seconds, text) => {
    expect(formatDuration(seconds)).toBe(text);
  });
});
