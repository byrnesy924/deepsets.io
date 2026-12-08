import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMockPlaysSource } from '../datasource/mockPlays';
import type { EdgeRef, Play } from '../datasource/playsContract';
import { createApiPlaysSource } from '../datasource/playsSource';
import { samplePayload } from '../testing/sampleGraph';
import { buildGraph } from './buildGraph';
import { edgesHoverable } from './edgeHit';
import { viewReducers } from './highlight';
import { formatTrack, groupBySet } from './plays';

const play = (over: Partial<Play> = {}): Play => ({
  date: '2024-01-01',
  dj: ['Ben UFO'],
  artist: 'A',
  track: 'T',
  ...over,
});
const edge: EdgeRef = { type: 'played', source: 'Ben UFO', target: 'Joy Orbison' };
const signal = new AbortController().signal;

afterEach(() => vi.unstubAllGlobals());

describe('rows', () => {
  it('adds the remixer only when the title does not name them', () => {
    expect(formatTrack(play({ remixer: 'B' }))).toBe('A – T (B remix)');
    expect(formatTrack(play({ track: 'Song (Joy Remix)', remixer: 'Joy' }))).toBe(
      'A – Song (Joy Remix)',
    );
  });

  it('groups by set (DJ + date), keeping order', () => {
    const sets = groupBySet([play(), play({ track: 'U' }), play({ date: '2023-01-01' })]);
    expect(sets.map((s) => [s.date, s.plays.length])).toEqual([
      ['2024-01-01', 2],
      ['2023-01-01', 1],
    ]);
  });
});

describe('link hover and drawing', () => {
  it('is off on the bare overview only', () => {
    expect(edgesHoverable(1, 0.2, {})).toBe(false);
    expect(edgesHoverable(0.1, 0.2, {})).toBe(true);
    expect(edgesHoverable(1, 0.2, { selectedId: 'Ben UFO' })).toBe(true);
  });

  it('draws only the open link, even over a path', () => {
    const graph = buildGraph(samplePayload());
    const [open, other] = graph.edges() as [string, string];
    const { edgeReducer } = viewReducers(graph, {
      selectedEdge: open,
      path: { nodes: ['Joy Orbison', 'Skream'], edges: new Set([other]) },
    });
    expect(edgeReducer(open, graph.getEdgeAttributes(open)).hidden).toBe(false);
    expect(edgeReducer(other, graph.getEdgeAttributes(other)).hidden).toBe(true);
  });
});

describe('plays sources', () => {
  it('mock pages up to the weight', async () => {
    const source = createMockPlaysSource({ graphVersion: 'v', weightOf: () => 60 });
    const first = await source.load(edge, null, signal);
    const second = await source.load(edge, first.nextCursor ?? null, signal);
    expect([first.plays.length, second.plays.length, second.nextCursor]).toEqual([50, 10, null]);
  });

  it('API: explains a 404 and rejects a bad shape', async () => {
    const source = createApiPlaysSource('/api/v1', 'v');
    vi.stubGlobal('fetch', async () => new Response('', { status: 404 }));
    await expect(source.load(edge, null, signal)).rejects.toThrow('newer map');
    vi.stubGlobal('fetch', async () => new Response('{"plays": 1}'));
    await expect(source.load(edge, null, signal)).rejects.toMatchObject({ kind: 'schema' });
  });
});
