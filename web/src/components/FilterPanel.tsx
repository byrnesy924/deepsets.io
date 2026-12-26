import { useId, useMemo } from 'react';
import type { EdgeTypeName } from '../datasource/contract';
import type { BrGraph } from '../graph/buildGraph';
import { EDGE_TYPES } from '../graph/edgeTypes';
import { EDGE_TYPE_NAMES, type EdgeFilter, NO_FILTER, edgeTypeCounts } from '../graph/filters';

type Props = {
  graph: BrGraph;
  filter: EdgeFilter;
  onChange: (filter: EdgeFilter) => void;
  /** Artists still shown (null: all). */
  shown: number | null;
};

/** Highest "at least N times" step; links are rarely repeated more often than this. */
const MAX_MIN_WEIGHT = 5;

/** Which links to show: by type and by how often they happened. Artists left without a
 * visible link are hidden, so a filter shows its own network. */
export function FilterPanel({ graph, filter, onChange, shown }: Props) {
  const counts = useMemo(() => edgeTypeCounts(graph), [graph]);
  const weightId = useId();
  const toggle = (type: EdgeTypeName) => {
    const types = new Set(filter.types);
    if (types.has(type)) types.delete(type);
    else types.add(type);
    onChange({ ...filter, types });
  };

  return (
    <div className="space-y-4 p-3 text-sm">
      <fieldset className="space-y-1.5">
        <legend className="mb-1.5 text-xs font-medium tracking-wide text-muted uppercase">
          Link types
        </legend>
        {EDGE_TYPE_NAMES.map((type) => (
          <label
            key={type}
            className="flex cursor-pointer items-center gap-2 pointer-coarse:min-h-11"
          >
            <input
              type="checkbox"
              checked={filter.types.has(type)}
              onChange={() => toggle(type)}
              className="size-4 accent-accent pointer-coarse:size-5"
            />
            <span className="flex-1">{EDGE_TYPES[type].label}</span>
            <span className="text-xs text-muted tabular-nums">{counts[type].toLocaleString()}</span>
          </label>
        ))}
      </fieldset>

      <div className="space-y-1.5">
        <label
          htmlFor={weightId}
          className="block text-xs font-medium tracking-wide text-muted uppercase"
        >
          Linked at least
        </label>
        <div className="flex items-center gap-3">
          <input
            id={weightId}
            type="range"
            min={1}
            max={MAX_MIN_WEIGHT}
            step={1}
            value={filter.minWeight}
            aria-valuetext={`${filter.minWeight} ${filter.minWeight === 1 ? 'time' : 'times'}`}
            onChange={(e) => onChange({ ...filter, minWeight: Number(e.target.value) })}
            className="flex-1 accent-accent pointer-coarse:h-10"
          />
          <span className="w-14 text-right tabular-nums">
            {filter.minWeight} {filter.minWeight === 1 ? 'time' : 'times'}
          </span>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-border pt-3 text-xs">
        <span className="text-muted tabular-nums" aria-live="polite">
          {shown === null
            ? 'Showing every artist'
            : `Showing ${shown.toLocaleString()} of ${graph.order.toLocaleString()} artists`}
        </span>
        <button
          type="button"
          onClick={() => onChange(NO_FILTER)}
          disabled={shown === null}
          className="rounded px-1.5 py-0.5 text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent disabled:text-muted disabled:no-underline pointer-coarse:px-3 pointer-coarse:py-3"
        >
          Reset
        </button>
      </div>
    </div>
  );
}
