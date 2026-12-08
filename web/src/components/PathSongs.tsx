import { useState } from 'react';
import type { PlaysSource } from '../datasource/playsSource';
import type { BrGraph } from '../graph/buildGraph';
import type { PathStep } from '../graph/paths';
import { edgeRef, formatTrack } from '../graph/plays';
import { useBatchPlays } from '../hooks/usePlays';

type Props = {
  graph: BrGraph;
  source: PlaysSource;
  steps: PathStep[];
  onOpenEdge: (edge: string) => void;
};

const buttonClass =
  'rounded text-left hover:underline focus-visible:outline-2 focus-visible:outline-accent';

/** Per step, a collapsed song list. Mount with key={the path's links}. */
export function PathSongs({ graph, source, steps, onOpenEdge }: Props) {
  const edges = steps.flatMap((step) => step.edges);
  const { state, load } = useBatchPlays(
    source,
    edges.map((edge) => edgeRef(graph, edge)),
  );
  const [open, setOpen] = useState<ReadonlySet<number>>(new Set());
  const label = (id: string) => graph.getNodeAttribute(id, 'label');

  const toggle = (i: number) => {
    const next = new Set(open);
    if (!next.delete(i)) next.add(i);
    setOpen(next);
    if (state.status === 'idle') load();
  };

  return (
    <div className="space-y-1">
      <p className="text-xs font-medium tracking-wide text-muted uppercase">Songs</p>
      {source.mocked && <p className="text-xs text-muted">Sample data.</p>}
      <ul className="max-h-48 space-y-1 overflow-y-auto">
        {steps.map((step, i) => {
          const count = step.edges.reduce((n, e) => n + graph.getEdgeAttribute(e, 'weight'), 0);
          return (
            <li key={`${step.from}->${step.to}`}>
              <button
                type="button"
                aria-expanded={open.has(i)}
                onClick={() => toggle(i)}
                className={`text-xs text-accent ${buttonClass}`}
              >
                {count} {count === 1 ? 'song' : 'songs'}: {label(step.from)} and {label(step.to)}
              </button>
              {open.has(i) && state.status === 'loading' && (
                <p className="text-xs text-muted">Loading…</p>
              )}
              {open.has(i) && state.status === 'error' && (
                <div role="alert" className="text-xs">
                  {state.error}{' '}
                  <button type="button" onClick={load} className={`text-accent ${buttonClass}`}>
                    Retry
                  </button>
                </div>
              )}
              {open.has(i) && state.status === 'ready' && (
                <ul className="space-y-0.5 pl-2 text-sm">
                  {step.edges.map((edge) => {
                    const result = state.results[edges.indexOf(edge)];
                    if (!result) return null;
                    return [
                      ...result.plays.map((play, j) => (
                        <li key={`${edge}:${j}`}>
                          <button
                            type="button"
                            onClick={() => onOpenEdge(edge)}
                            className={buttonClass}
                          >
                            {formatTrack(play)}
                          </button>
                        </li>
                      )),
                      result.total > result.plays.length && (
                        <li key={`${edge}:more`}>
                          <button
                            type="button"
                            onClick={() => onOpenEdge(edge)}
                            className={`text-xs text-accent ${buttonClass}`}
                          >
                            See all {result.total}
                          </button>
                        </li>
                      ),
                    ];
                  })}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
