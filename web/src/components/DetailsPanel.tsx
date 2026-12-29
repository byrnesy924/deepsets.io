import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react';
import type { SetsSource } from '../datasource/setsSource';
import type { BrGraph } from '../graph/buildGraph';
import { neighbourGroups, type NeighbourGroup } from '../graph/neighbours';
import { ArtistSets } from './ArtistSets';

const COLLAPSED_COUNT = 25;

type Props = {
  graph: BrGraph;
  nodeId: string;
  /** Community colour in the current theme. */
  colour: string;
  /** Extra classes from the rail that positions the panel (GraphExplorer). */
  className?: string;
  communityCount: number;
  /** Shown between the header and the neighbour lists (the path finder). */
  children?: ReactNode;
  onSelect: (id: string) => void;
  onClose: () => void;
  /** Open a link's songs; null when that feature is off. */
  onOpenEdge: ((edge: string) => void) | null;
  /** The artist's sets, listed first; null when this graph has no sets file. */
  sets?: SetsSource | null;
};

/**
 * Plain-DOM details for the selected artist. Mount with key={nodeId} so "Show all" state
 * resets per artist. Focus moves to the heading so keyboard and screen-reader users land here.
 */
export function DetailsPanel({
  graph,
  nodeId,
  colour,
  className = '',
  communityCount,
  onSelect,
  onClose,
  onOpenEdge,
  sets = null,
  children,
}: Props) {
  const node = graph.getNodeAttributes(nodeId);
  const groups = useMemo(() => neighbourGroups(graph, nodeId), [graph, nodeId]);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const headingId = useId();

  useEffect(() => {
    headingRef.current?.focus({ preventScroll: true });
  }, []);

  return (
    <aside
      aria-labelledby={headingId}
      className={`flex w-80 flex-col overflow-hidden rounded-lg border border-border bg-surface/95 shadow-xl backdrop-blur ${className}`}
    >
      <div className="flex items-start justify-between gap-3 border-b border-border p-4">
        <div className="min-w-0 space-y-1">
          <h2
            id={headingId}
            ref={headingRef}
            tabIndex={-1}
            className="text-base font-medium break-words focus:outline-none"
          >
            {node.label}
          </h2>
          <p className="flex items-center gap-2 text-xs text-muted">
            <span aria-hidden className="size-2 rounded-full" style={{ background: colour }} />
            Community {node.community + 1} of {communityCount} ·{' '}
            {node.communitySize.toLocaleString()} artists
          </p>
          <p className="text-xs text-muted">
            {graph.neighbors(nodeId).length.toLocaleString()} connected artists
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close details"
          className="-m-1 rounded p-1 text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-accent pointer-coarse:-m-3.5 pointer-coarse:p-3.5"
        >
          <svg aria-hidden viewBox="0 0 16 16" className="size-4" fill="none" stroke="currentColor">
            <path d="M4 4l8 8M12 4l-8 8" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
        </button>
      </div>
      {children}
      <div className="flex-1 space-y-5 overflow-y-auto p-4">
        {sets !== null && <ArtistSets source={sets} nodeId={nodeId} />}
        {groups.map((group) => (
          <RelationList
            key={group.relation}
            group={group}
            onSelect={onSelect}
            onOpenEdge={onOpenEdge}
          />
        ))}
      </div>
    </aside>
  );
}

function RelationList({
  group,
  onSelect,
  onOpenEdge,
}: {
  group: NeighbourGroup;
  onSelect: (id: string) => void;
  onOpenEdge: ((edge: string) => void) | null;
}) {
  const [expanded, setExpanded] = useState(false);
  const items = expanded ? group.items : group.items.slice(0, COLLAPSED_COUNT);
  const hidden = group.items.length - items.length;
  const headingId = useId();

  return (
    // Named section = a "region" landmark, so screen-reader users can jump between relations.
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="mb-1.5 text-xs font-medium tracking-wide text-muted uppercase">
        {group.label} <span className="tabular-nums">({group.items.length})</span>
      </h3>
      <ul className="space-y-0.5">
        {items.map((item) => (
          <li key={item.id} className="flex items-baseline gap-1 pointer-coarse:items-center">
            <button
              type="button"
              onClick={() => onSelect(item.id)}
              className="flex min-w-0 flex-1 items-baseline justify-between gap-2 rounded px-1.5 py-0.5 text-left text-sm hover:bg-border focus-visible:outline-2 focus-visible:outline-accent pointer-coarse:py-3"
            >
              <span className="truncate">{item.label}</span>
              {item.weight > 1 && onOpenEdge === null && (
                <span className="shrink-0 text-xs text-muted tabular-nums">
                  <span aria-hidden>×{item.weight}</span>
                  <span className="sr-only">, {item.weight} times</span>
                </span>
              )}
            </button>
            {onOpenEdge !== null && (
              <button
                type="button"
                onClick={() => onOpenEdge(item.edge)}
                aria-label={`${item.weight} ${item.weight === 1 ? 'song' : 'songs'}: ${group.label} ${item.label}`}
                className="shrink-0 rounded px-1.5 text-xs text-muted tabular-nums hover:bg-border hover:text-fg focus-visible:outline-2 focus-visible:outline-accent pointer-coarse:min-h-11 pointer-coarse:min-w-11"
              >
                ♪ {item.weight}
              </button>
            )}
          </li>
        ))}
      </ul>
      {hidden > 0 && (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="mt-1 px-1.5 text-xs text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent pointer-coarse:py-3"
        >
          Show all {group.items.length}
        </button>
      )}
    </section>
  );
}
