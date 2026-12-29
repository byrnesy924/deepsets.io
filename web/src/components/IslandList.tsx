import { useMemo } from 'react';
import type { BrGraph } from '../graph/buildGraph';
import { computeIslands } from '../graph/islands';
import { type GraphPalette, communityColour } from '../graph/style';

type Props = {
  graph: BrGraph;
  palette: GraphPalette;
  island: number | null;
  onPick: (community: number | null) => void;
};

/** Name of an island for lists and announcements: its most connected artists. */
export function islandName(topArtists: readonly string[], count = 2): string {
  return topArtists.slice(0, count).join(' · ');
}

/**
 * Every community as a button, largest first, named after its most connected artists. The
 * map's island labels are canvas-only; this is the same overview for keyboard and screen-reader
 * users, and a way for everyone to browse and jump to an island.
 */
export function IslandList({ graph, palette, island, onPick }: Props) {
  const islands = useMemo(() => computeIslands(graph, 3), [graph]);
  return (
    <div className="space-y-2 p-2">
      {island !== null && (
        <button
          type="button"
          onClick={() => onPick(null)}
          className="w-full rounded px-2 py-1 text-left text-xs text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent pointer-coarse:py-3"
        >
          Show every island
        </button>
      )}
      <ul aria-label="Islands (communities), largest first" className="space-y-0.5">
        {islands.map((i) => (
          <li key={i.community}>
            <button
              type="button"
              aria-pressed={i.community === island}
              onClick={() => onPick(i.community === island ? null : i.community)}
              className="flex w-full items-start gap-2 rounded px-2 py-1 text-left text-sm hover:bg-border focus-visible:outline-2 focus-visible:outline-accent aria-pressed:bg-border pointer-coarse:py-2.5"
            >
              <span
                aria-hidden
                className="mt-1.5 size-2 shrink-0 rounded-full"
                style={{ background: communityColour(i.community, palette) }}
              />
              <span className="min-w-0 flex-1">
                <span className="block truncate">{islandName(i.topArtists)}</span>
                {i.topArtists[2] !== undefined && (
                  <span className="block truncate text-xs text-muted">also {i.topArtists[2]}</span>
                )}
              </span>
              <span className="shrink-0 pt-0.5 text-xs text-muted tabular-nums">
                {i.size.toLocaleString()}
                <span className="sr-only"> artists</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
