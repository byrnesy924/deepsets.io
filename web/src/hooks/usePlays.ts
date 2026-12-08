import { useCallback, useEffect, useRef, useState } from 'react';
import { toGraphLoadError } from '../datasource/errors';
import type { EdgePlays, EdgeRef, Play } from '../datasource/playsContract';
import type { PlaysSource } from '../datasource/playsSource';

type EdgeState = {
  status: 'loading' | 'ready' | 'error';
  plays: Play[];
  total: number;
  cursor: string | null;
  error: string | null;
};

const LOADING: EdgeState = { status: 'loading', plays: [], total: 0, cursor: null, error: null };

/** Pages of one link's plays. Mount with key={edge key}, so state never crosses links. */
export function useEdgePlays(source: PlaysSource, edge: EdgeRef) {
  const [state, setState] = useState<EdgeState>(LOADING);
  const abortRef = useRef<AbortController | null>(null);
  // The link is fixed for the life of the component (see key above).
  const [fixedEdge] = useState(edge);

  const load = useCallback(
    (cursor: string | null) => {
      abortRef.current?.abort();
      const abort = new AbortController();
      abortRef.current = abort;
      setState((s) => ({ ...s, status: 'loading', error: null }));
      source.load(fixedEdge, cursor, abort.signal).then(
        (page) => {
          if (abort.signal.aborted) return;
          setState((s) => ({
            status: 'ready',
            plays: cursor === null ? page.plays : [...s.plays, ...page.plays],
            total: page.total,
            cursor: page.nextCursor ?? null,
            error: null,
          }));
        },
        (err: unknown) => {
          if (abort.signal.aborted) return;
          setState((s) => ({ ...s, status: 'error', error: toGraphLoadError(err).message }));
        },
      );
    },
    [source, fixedEdge],
  );

  useEffect(() => {
    load(null);
    return () => abortRef.current?.abort();
  }, [load]);

  return {
    ...state,
    loadMore: () => load(state.cursor),
    retry: () => load(state.plays.length > 0 ? state.cursor : null),
  };
}

export type BatchState =
  | { status: 'idle' | 'loading' }
  | { status: 'ready'; results: EdgePlays[] }
  | { status: 'error'; error: string };

/** One request for all of a path's links, made when first asked. Mount with key={path}. */
export function useBatchPlays(source: PlaysSource, edges: EdgeRef[]) {
  const [state, setState] = useState<BatchState>({ status: 'idle' });
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);

  const load = () => {
    abortRef.current?.abort();
    const abort = new AbortController();
    abortRef.current = abort;
    setState({ status: 'loading' });
    source.loadBatch(edges, abort.signal).then(
      (results) => {
        if (!abort.signal.aborted) setState({ status: 'ready', results });
      },
      (err: unknown) => {
        if (!abort.signal.aborted) {
          setState({ status: 'error', error: toGraphLoadError(err).message });
        }
      },
    );
  };

  return { state, load };
}
