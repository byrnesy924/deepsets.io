import { Fragment, useEffect, useId, useRef } from 'react';
import type { EdgeRef } from '../datasource/playsContract';
import type { PlaysSource } from '../datasource/playsSource';
import { describeLink, formatTrack, groupBySet } from '../graph/plays';
import { useEdgePlays } from '../hooks/usePlays';

type Props = {
  source: PlaysSource;
  edge: EdgeRef;
  label: (id: string) => string;
  hasNode: (id: string) => boolean;
  className?: string;
  onSelect: (id: string) => void;
  onClose: () => void;
};

const linkClass = 'rounded hover:underline focus-visible:outline-2 focus-visible:outline-accent';

/** The plays behind one link, grouped by set. Mount with key={edge key}. */
export function EdgeSongsPanel({
  source,
  edge,
  label,
  hasNode,
  className = '',
  onSelect,
  onClose,
}: Props) {
  const { status, plays, total, cursor, error, loadMore, retry } = useEdgePlays(source, edge);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const headingId = useId();

  useEffect(() => {
    headingRef.current?.focus({ preventScroll: true });
  }, []);

  const artist = (id: string) => (
    <button type="button" className={linkClass} onClick={() => onSelect(id)}>
      {label(id)}
    </button>
  );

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
            className="text-base font-medium focus:outline-none"
          >
            Songs on this link
          </h2>
          <p className="text-sm break-words">
            {artist(edge.source)} <span aria-hidden>→</span> {artist(edge.target)}
          </p>
          <p className="text-xs text-muted">
            {describeLink(edge.type, label(edge.source), label(edge.target))}
          </p>
          <p role="status" className="text-xs text-muted">
            {status === 'loading' && 'Loading plays…'}
            {status === 'ready' && `${total} ${total === 1 ? 'play' : 'plays'}`}
          </p>
          {source.mocked && (
            <p className="text-xs text-muted">Sample data: real songs aren’t connected yet.</p>
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close songs"
          className="-m-1 rounded p-1 text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-accent pointer-coarse:-m-3.5 pointer-coarse:p-3.5"
        >
          <svg aria-hidden viewBox="0 0 16 16" className="size-4" fill="none" stroke="currentColor">
            <path d="M4 4l8 8M12 4l-8 8" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
        </button>
      </div>
      <div
        role="region"
        aria-label="Plays"
        tabIndex={0}
        className="flex-1 space-y-4 overflow-y-auto p-4 text-sm focus-visible:outline-2 focus-visible:outline-accent"
      >
        {groupBySet(plays).map((set) => (
          <section key={set.key}>
            <h3 className="mb-1 text-xs font-medium text-muted">
              {set.date} ·{' '}
              {set.dj.map((dj, i) => (
                <Fragment key={dj}>
                  {i > 0 && ' & '}
                  {hasNode(dj) ? artist(dj) : dj}
                </Fragment>
              ))}{' '}
              · {set.plays.length} {set.plays.length === 1 ? 'track' : 'tracks'}
            </h3>
            <ul className="space-y-0.5">
              {set.plays.map((play, i) => (
                <li key={i} className="break-words">
                  {formatTrack(play)}
                </li>
              ))}
            </ul>
          </section>
        ))}
        {error !== null && (
          <div role="alert" className="space-y-1">
            <p>{error}</p>
            <button type="button" onClick={retry} className={`text-accent ${linkClass}`}>
              Retry
            </button>
          </div>
        )}
        {status === 'ready' && cursor !== null && (
          <button type="button" onClick={loadMore} className={`text-xs text-accent ${linkClass}`}>
            Load more
          </button>
        )}
      </div>
    </aside>
  );
}
