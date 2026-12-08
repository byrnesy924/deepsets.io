// Pure helpers for showing the plays behind a link.
import type { EdgeRef, Play } from '../datasource/playsContract';
import type { BrGraph } from './buildGraph';

export function edgeRef(graph: BrGraph, edge: string): EdgeRef {
  return {
    type: graph.getEdgeAttribute(edge, 'kind'),
    source: graph.source(edge),
    target: graph.target(edge),
  };
}

/** "Artist – Track", adding the remixer only when the title doesn't already name them. */
export function formatTrack(play: Play): string {
  const base = `${play.artist} – ${play.track}`;
  const { remixer } = play;
  if (!remixer || play.track.toLowerCase().includes(remixer.toLowerCase())) return base;
  return `${base} (${remixer} remix)`;
}

export type PlaySet = { key: string; date: string; dj: string[]; plays: Play[] };

/** Group by set (DJ + date), keeping the order given (the API sends newest first). */
export function groupBySet(plays: readonly Play[]): PlaySet[] {
  const sets = new Map<string, PlaySet>();
  for (const play of plays) {
    const key = play.setKey ?? `${play.date}|${play.dj.join('&')}`;
    const set = sets.get(key);
    if (set) set.plays.push(play);
    else sets.set(key, { key, date: play.date, dj: play.dj, plays: [play] });
  }
  return [...sets.values()];
}

/** A sentence for the link, in the edge's own direction. */
export function describeLink(kind: EdgeRef['type'], a: string, b: string): string {
  switch (kind) {
    case 'played':
      return `${a} played remixes by ${b}`;
    case 'remixed':
      return `${a} remixed ${b}`;
    case 'collab':
      return `${a} collaborated with ${b}`;
    case 'b2b':
      return `${a} played back to back with ${b}`;
  }
}
