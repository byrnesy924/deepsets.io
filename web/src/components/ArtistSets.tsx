import { useCallback, useEffect, useId, useState } from 'react';
import type { ArtistSet, ArtistSets as Sets } from '../datasource/setsContract';
import { setsOf } from '../datasource/setsContract';
import type { SetsSource } from '../datasource/setsSource';

const COLLAPSED_COUNT = 5;

type State =
  { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready'; sets: Sets };

/** One artist's sets from the shared file; `retry` after a failure. */
export function useArtistSets(source: SetsSource, nodeId: string) {
  const [state, setState] = useState<State>({ status: 'loading' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: 'loading' });
    source.load(controller.signal).then(
      (file) => setState({ status: 'ready', sets: setsOf(file, nodeId) }),
      (err: unknown) => {
        if (controller.signal.aborted) return;
        setState({ status: 'error', message: err instanceof Error ? err.message : String(err) });
      },
    );
    return () => controller.abort();
  }, [source, nodeId, attempt]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { state, retry };
}

/** "58 min", "1 h 18 min"; '' when unknown. */
export function formatDuration(seconds: number | undefined): string {
  if (seconds === undefined) return '';
  const minutes = Math.round(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours === 0) return `${minutes} min`;
  const rest = minutes % 60;
  return rest === 0 ? `${hours} h` : `${hours} h ${rest} min`;
}

/**
 * The artist's Boiler Room sets, shown first in the details panel: the sets they DJ'd, then
 * the sets where their tracks were played. Each row links to the tracklist and, when there is
 * one, the YouTube recording.
 */
export function ArtistSets({ source, nodeId }: { source: SetsSource; nodeId: string }) {
  const { state, retry } = useArtistSets(source, nodeId);

  if (state.status === 'loading') {
    return (
      <p role="status" className="text-xs text-muted">
        Loading sets…
      </p>
    );
  }
  if (state.status === 'error') {
    return (
      <p role="alert" className="text-xs text-muted">
        Couldn&apos;t load sets.{' '}
        <button
          type="button"
          onClick={retry}
          className="text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent"
        >
          Retry
        </button>
      </p>
    );
  }
  return (
    <>
      <SetTable label="Sets they have played" sets={state.sets.played} />
      <SetTable label="Sets they appear in" sets={state.sets.appearsIn} />
    </>
  );
}

function SetTable({ label, sets }: { label: string; sets: ArtistSet[] }) {
  const [expanded, setExpanded] = useState(false);
  const rows = expanded ? sets : sets.slice(0, COLLAPSED_COUNT);
  const hidden = sets.length - rows.length;
  const headingId = useId();

  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="mb-1.5 text-xs font-medium tracking-wide text-muted uppercase">
        {label} <span className="tabular-nums">({sets.length})</span>
      </h3>
      {sets.length === 0 ? (
        <p className="px-1.5 text-xs text-muted">None in the data.</p>
      ) : (
        <table className="w-full table-fixed border-collapse text-sm">
          <thead className="sr-only">
            <tr>
              <th scope="col">Date</th>
              <th scope="col">Set</th>
              <th scope="col">Links</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((set) => (
              <SetRow key={set.id} set={set} />
            ))}
          </tbody>
        </table>
      )}
      {hidden > 0 && (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="mt-1 px-1.5 text-xs text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent"
        >
          Show all {sets.length}
        </button>
      )}
    </section>
  );
}

function SetRow({ set }: { set: ArtistSet }) {
  const detail = [set.event, formatDuration(set.duration)].filter(Boolean).join(' · ');
  const link =
    'rounded text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent';
  return (
    <tr className="border-t border-border align-top first:border-t-0">
      <td className="w-[4.75rem] py-1 pr-2 pl-1.5 text-xs text-muted tabular-nums">
        {set.date || '—'}
      </td>
      <td className="py-1 pr-2">
        <span className="block break-words">{set.title}</span>
        {detail && <span className="block text-xs text-muted">{detail}</span>}
      </td>
      <td className="w-[4.25rem] py-1 text-xs">
        {set.youtube !== undefined && (
          <a
            href={set.youtube}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={`Watch ${set.title} on YouTube`}
            className={`block ${link}`}
          >
            YouTube
          </a>
        )}
        <a
          href={set.url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Tracklist for ${set.title} on 1001Tracklists`}
          className={`block ${link}`}
        >
          Tracklist
        </a>
      </td>
    </tr>
  );
}
