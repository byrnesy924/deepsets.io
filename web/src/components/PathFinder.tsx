import type { ReactNode } from 'react';
import type { PathStep } from '../graph/paths';
import type { SearchIndex } from '../graph/search';
import { SearchBox } from './SearchBox';

type Props = {
  index: SearchIndex;
  colourOf: (id: string) => string;
  label: (id: string) => string;
  from: string;
  /** The other artist, once picked (null: show the picker). */
  target: string | null;
  /** Steps of the path, or null when the two artists aren't connected. */
  steps: PathStep[] | null;
  filtersOn: boolean;
  onTarget: (id: string | null) => void;
  onSelect: (id: string) => void;
  /** Shown under the steps (the path's songs). */
  children?: ReactNode;
};

/** "How is this artist connected to that one?": pick a second artist, see the chain of links. */
export function PathFinder({
  index,
  colourOf,
  label,
  from,
  target,
  steps,
  filtersOn,
  onTarget,
  onSelect,
  children,
}: Props) {
  if (target === null) {
    return (
      <div className="border-b border-border p-4">
        <SearchBox
          index={index}
          colourOf={colourOf}
          onSelect={(id) => onTarget(id === from ? null : id)}
          label={`Find a path from ${label(from)} to another artist`}
          placeholder="Path to another artist…"
        />
      </div>
    );
  }

  return (
    <section aria-label="Path" className="space-y-2 border-b border-border p-4">
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="text-xs font-medium tracking-wide text-muted uppercase">
          Path to {label(target)}
          {steps !== null && (
            <span className="tabular-nums">
              {' '}
              ({steps.length} {steps.length === 1 ? 'link' : 'links'})
            </span>
          )}
        </h3>
        <button
          type="button"
          onClick={() => onTarget(null)}
          className="shrink-0 rounded px-1 text-xs text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent"
        >
          Clear path
        </button>
      </div>
      {steps === null ? (
        <p className="text-sm text-muted">
          Not connected{filtersOn ? ' through the links the filters show' : ''}.
        </p>
      ) : (
        <ol className="space-y-1 text-sm">
          <li className="font-medium">{label(from)}</li>
          {steps.map((step) => (
            <li key={`${step.from}->${step.to}`} className="flex items-baseline gap-1.5">
              <span className="shrink-0 text-xs text-muted">{step.relation}</span>{' '}
              <button
                type="button"
                onClick={() => onSelect(step.to)}
                className="truncate rounded px-1 text-left hover:bg-border focus-visible:outline-2 focus-visible:outline-accent"
              >
                {label(step.to)}
              </button>
            </li>
          ))}
        </ol>
      )}
      {children}
    </section>
  );
}
