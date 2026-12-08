// Stand-in for the plays API: deterministic, obviously fake rows, as many as the edge's weight.
import { GraphLoadError } from './errors';
import type { EdgePlays, EdgeRef, Play } from './playsContract';
import { BATCH_PAGE_SIZE, PAGE_SIZE, type PlaysSource } from './playsSource';

function samplePlay(edge: EdgeRef, i: number): Play {
  // Three tracks per set, a set a month, newest first.
  const date = new Date(Date.UTC(2024, 0, 1) - Math.floor(i / 3) * 30 * 86_400_000)
    .toISOString()
    .slice(0, 10);
  const track = `Sample track ${i + 1}`;
  const { source, target } = edge;
  switch (edge.type) {
    case 'played':
      return { date, dj: [source], artist: 'Sample artist', track, remixer: target };
    case 'remixed':
      return { date, dj: ['Sample DJ'], artist: target, track, remixer: source };
    case 'collab':
      return { date, dj: ['Sample DJ'], artist: `${source} & ${target}`, track };
    case 'b2b':
      return { date, dj: [source, target], artist: 'Sample artist', track };
  }
}

export function createMockPlaysSource(options: {
  graphVersion: string;
  weightOf: (edge: EdgeRef) => number;
  /** Fail the first request (`?plays=fail`), to exercise the error state. */
  failFirst?: boolean;
}): PlaysSource {
  let failNext = options.failFirst ?? false;
  // Waits a tick so an already-aborted request (React's dev double-run) doesn't use up the failure.
  const failOnce = async (signal: AbortSignal) => {
    await Promise.resolve();
    if (!failNext || signal.aborted) return;
    failNext = false;
    throw new GraphLoadError('http', 'The server answered 502.');
  };
  const page = (edge: EdgeRef, from: number, size: number): EdgePlays => {
    const total = options.weightOf(edge);
    const to = Math.min(total, from + size);
    return {
      graphVersion: options.graphVersion,
      edge,
      total,
      plays: Array.from({ length: to - from }, (_, i) => samplePlay(edge, from + i)),
      nextCursor: to < total ? String(to) : null,
    };
  };
  return {
    mocked: true,
    load: async (edge, cursor, signal) => {
      await failOnce(signal);
      return page(edge, Number(cursor ?? 0), PAGE_SIZE);
    },
    loadBatch: async (edges, signal) => {
      await failOnce(signal);
      return edges.map((edge) => page(edge, 0, BATCH_PAGE_SIZE));
    },
  };
}
