import { type ReactNode, useMemo } from 'react';
import type { BrGraph } from '../graph/buildGraph';
import { computeIslands } from '../graph/islands';
import { type GraphPalette, communityColour } from '../graph/style';

type Props = { graph: BrGraph; palette: GraphPalette };

/**
 * Collapsible key to the map. Communities are named after their most connected artist, so the
 * colour is never the only way to tell them apart.
 */
export function Legend({ graph, palette }: Props) {
  const coloured = useMemo(
    () => computeIslands(graph, 1).slice(0, palette.communities.length),
    [graph, palette.communities.length],
  );

  return (
    // Grows upwards from the bottom, so it is capped to stop short of the search / Ask / Explore
    // stack at the top left (11rem is that stack plus a gap): otherwise its toggle ends up under
    // those buttons and it can't be closed. On phones it is also kept to half the map's height.
    <details className="group absolute bottom-3 left-15 max-h-[calc(100%-11rem)] w-64 max-w-[calc(100%-4.5rem)] overflow-y-auto rounded-lg border border-border bg-surface/95 text-xs shadow-lg backdrop-blur max-sm:max-h-[min(50%,calc(100%-11rem))]">
      <summary className="sticky top-0 flex cursor-pointer list-none items-center justify-between bg-surface px-3 py-2.5 font-medium select-none focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent [&::-webkit-details-marker]:hidden">
        Legend
        <svg
          aria-hidden
          viewBox="0 0 16 16"
          className="size-3.5 text-muted transition-transform group-open:rotate-180"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
        >
          <path d="M4 10l4-4 4 4" />
        </svg>
      </summary>
      <div className="space-y-4 border-t border-border px-3 pt-3 pb-3.5">
        <section aria-label="Communities" className="space-y-1.5">
          <h2 className="font-medium tracking-wide text-muted uppercase">Communities</h2>
          <ul className="space-y-1">
            {coloured.map((island) => (
              <li key={island.community} className="flex items-center gap-2">
                <Swatch colour={communityColour(island.community, palette)} />
                <span className="truncate">{island.topArtists[0]}</span>
                <span className="ml-auto shrink-0 text-muted tabular-nums">
                  {island.size.toLocaleString()}
                </span>
              </li>
            ))}
            <li className="flex items-center gap-2">
              <Swatch colour={palette.other} />
              <span>Other communities</span>
            </li>
          </ul>
          <p className="text-muted">Named after their most connected artist.</p>
        </section>

        <section aria-label="Reading the map" className="space-y-2">
          <h2 className="font-medium tracking-wide text-muted uppercase">Reading the map</h2>
          <Row
            mark={
              <svg aria-hidden viewBox="0 0 24 12" className="h-3 w-6">
                <circle cx="5" cy="6" r="2.5" fill={palette.other} />
                <circle cx="16" cy="6" r="5" fill={palette.other} />
              </svg>
            }
          >
            Size: how connected an artist is
          </Row>
          <Row mark={<Line colour={palette.selectedEdge} />}>
            Line: linked in a live streamed set
          </Row>
          <Row mark={<Line colour={palette.bundle} width={3} />}>
            Zoomed out: strongest links between communities
          </Row>
        </section>

        <section aria-label="Selected artist" className="space-y-2">
          <h2 className="font-medium tracking-wide text-muted uppercase">Selected artist</h2>
          <Row mark={<Line colour={palette.selectedEdge} arrow />}>
            Played or remixed: the arrow points to the track&apos;s artist
          </Row>
          <Row mark={<Line colour={palette.workedTogetherEdge} />}>
            Collaborated or played back to back
          </Row>
        </section>
      </div>
    </details>
  );
}

function Swatch({ colour }: { colour: string }) {
  return (
    <span aria-hidden className="size-2.5 shrink-0 rounded-full" style={{ background: colour }} />
  );
}

function Row({ mark, children }: { mark: ReactNode; children: ReactNode }) {
  return (
    <p className="flex items-start gap-2">
      <span className="mt-0.5 flex w-6 shrink-0 justify-center">{mark}</span>
      <span>{children}</span>
    </p>
  );
}

function Line({
  colour,
  width = 1.5,
  arrow = false,
}: {
  colour: string;
  width?: number;
  arrow?: boolean;
}) {
  return (
    <svg
      aria-hidden
      viewBox="0 0 24 12"
      className="h-3 w-6"
      stroke={colour}
      strokeWidth={width}
      strokeLinecap="round"
      fill="none"
    >
      <path d={arrow ? 'M2 6h16' : 'M2 6h20'} />
      {arrow && (
        <path d="M17 2.5l4.5 3.5-4.5 3.5z" fill={colour} strokeWidth={1} strokeLinejoin="round" />
      )}
    </svg>
  );
}
