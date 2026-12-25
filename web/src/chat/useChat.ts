// React glue for the chat: owns the reducer, the in-flight request (AbortController) and the
// limits the server told us about. Conversations live in memory only (privacy, simplicity).
import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { CHAT_URL } from '../config';
import type { ChatError } from './events';
import { buildMessages } from './request';
import { INITIAL_CHAT, chatReducer, historyOf } from './state';
import {
  type ChatContext,
  ChatFailure,
  type ChatTransport,
  createFetchTransport,
  streamChat,
} from './transport';

/** The real API when VITE_CHAT_URL is set; otherwise the recorded mock (its own lazy chunk). */
async function defaultTransport(): Promise<ChatTransport> {
  if (CHAT_URL !== null) return createFetchTransport(CHAT_URL);
  const { createMockTransport } = await import('./mockTransport');
  return createMockTransport();
}

export function useChat(getContext: () => ChatContext, transport?: ChatTransport) {
  const [state, dispatch] = useReducer(chatReducer, INITIAL_CHAT);
  const [blockedUntil, setBlockedUntil] = useState<number | null>(null);
  // Why the chat is closed (over budget, or this visitor locked out), shown under the input.
  const [closed, setClosed] = useState<string | null>(null);

  // Read by async code after awaits: refs always hold the latest value.
  const stateRef = useRef(state);
  const contextRef = useRef(getContext);
  const controllerRef = useRef<AbortController | null>(null);
  const transportRef = useRef<Promise<ChatTransport> | null>(null);
  useEffect(() => {
    stateRef.current = state;
    contextRef.current = getContext;
  });
  useEffect(() => () => controllerRef.current?.abort(), []); // unmount cancels the request

  const getTransport = useCallback(() => {
    transportRef.current ??= transport ? Promise.resolve(transport) : defaultTransport();
    return transportRef.current;
  }, [transport]);

  const onError = useCallback((error: ChatError) => {
    if (error.code === 'over_budget') setClosed('Chat is resting for today. The map still works.');
    if (error.code === 'locked_out') {
      setClosed(
        'Chat is locked for 24 hours after repeated off-topic questions. The map still works.',
      );
    }
    if (error.code === 'rate_limited') {
      setBlockedUntil(Date.now() + (error.retryAfterSeconds ?? 10) * 1000);
    }
  }, []);

  const run = useCallback(
    async (id: string, question: string) => {
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      const current = stateRef.current;
      const request = {
        clientRequestId: crypto.randomUUID(),
        conversationId: current.conversationId,
        messages: buildMessages(historyOf(current.turns, id), question),
        context: contextRef.current(),
      };
      try {
        const t = await getTransport();
        await streamChat(t, request, controller.signal, (event) => {
          dispatch({ type: 'event', id, event });
          if (event.type === 'error') onError(event.data);
        });
      } catch (e) {
        if (controller.signal.aborted) return; // Stop already marked the turn
        const error =
          e instanceof ChatFailure ? e.error : { code: 'internal' as const, message: String(e) };
        if (!(e instanceof ChatFailure)) console.error(e);
        dispatch({ type: 'fail', id, error });
        onError(error);
      } finally {
        if (controllerRef.current === controller) controllerRef.current = null;
      }
    },
    [getTransport, onError],
  );

  const send = useCallback(
    (question: string) => {
      const id = crypto.randomUUID();
      dispatch({ type: 'send', id, question });
      // The reducer runs before the next render; give run() the turn list it will see.
      stateRef.current = chatReducer(stateRef.current, { type: 'send', id, question });
      void run(id, question);
    },
    [run],
  );

  const retry = useCallback(
    (id: string) => {
      const turn = stateRef.current.turns.find((t) => t.id === id);
      if (turn === undefined) return;
      dispatch({ type: 'retry', id });
      void run(id, turn.question);
    },
    [run],
  );

  const stop = useCallback(() => {
    const active = stateRef.current.turns.find(
      (t) => t.status === 'pending' || t.status === 'streaming',
    );
    controllerRef.current?.abort();
    if (active !== undefined) dispatch({ type: 'stop', id: active.id });
  }, []);

  const rate = useCallback(
    (id: string, rating: 'up' | 'down') => {
      const { conversationId, turns } = stateRef.current;
      const turn = turns.find((t) => t.id === id);
      if (turn === undefined || turn.messageId === null || conversationId === null) return;
      dispatch({ type: 'rate', id, rating });
      // Failures are silent for the user (contract 6.5); log them for us.
      void getTransport()
        .then((t) =>
          t.feedback({
            conversationId,
            messageId: turn.messageId as string,
            rating,
            question: turn.question,
            answer: turn.answer,
          }),
        )
        .then((r) => {
          if (!r.ok) console.warn(`Chat feedback failed: HTTP ${r.status}`);
        })
        .catch((e: unknown) => console.warn('Chat feedback failed', e));
    },
    [getTransport],
  );

  const clear = useCallback(() => {
    controllerRef.current?.abort();
    dispatch({ type: 'clear' });
  }, []);

  return { state, send, retry, stop, rate, clear, blockedUntil, closed };
}
