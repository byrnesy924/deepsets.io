// Chat state as an explicit state machine: a reducer over turns. Each turn goes
//   pending -> streaming -> done | stopped | error
// (pending: request sent, nothing back yet; streaming: `meta` arrived). Pure, so it is tested
// without React or a network.
import type { ChatError, ChatEvent, FocusData, ToolData } from './events';

export type TurnStatus = 'pending' | 'streaming' | 'done' | 'stopped' | 'error';

export type Turn = {
  /** Client id; a retry keeps it (the turn is replaced in place). */
  id: string;
  question: string;
  status: TurnStatus;
  answer: string;
  /** Progress line ("Finding a path…"); cleared by the first answer text. */
  progress: string | null;
  focuses: FocusData[];
  suggestions: string[];
  tools: ToolData[];
  messageId: string | null;
  graphVersion: string | null;
  stopReason: string | null;
  error: ChatError | null;
  rating: 'up' | 'down' | null;
};

export type ChatState = { conversationId: string | null; turns: Turn[] };

export const INITIAL_CHAT: ChatState = { conversationId: null, turns: [] };

export type ChatAction =
  | { type: 'send'; id: string; question: string }
  | { type: 'retry'; id: string }
  | { type: 'event'; id: string; event: ChatEvent }
  | { type: 'fail'; id: string; error: ChatError }
  | { type: 'stop'; id: string }
  | { type: 'rate'; id: string; rating: 'up' | 'down' }
  | { type: 'clear' };

const fresh = (id: string, question: string): Turn => ({
  id,
  question,
  status: 'pending',
  answer: '',
  progress: null,
  focuses: [],
  suggestions: [],
  tools: [],
  messageId: null,
  graphVersion: null,
  stopReason: null,
  error: null,
  rating: null,
});

export const isActive = (turn: Turn) => turn.status === 'pending' || turn.status === 'streaming';

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  if (action.type === 'clear') return INITIAL_CHAT;
  if (action.type === 'send') {
    return { ...state, turns: [...state.turns, fresh(action.id, action.question)] };
  }
  const update = (fn: (turn: Turn) => Turn): ChatState => ({
    ...state,
    turns: state.turns.map((t) => (t.id === action.id ? fn(t) : t)),
  });

  switch (action.type) {
    case 'retry':
      return update((t) => fresh(t.id, t.question));
    case 'stop':
      return update((t) => (isActive(t) ? { ...t, status: 'stopped', progress: null } : t));
    case 'fail':
      return update((t) =>
        isActive(t) ? { ...t, status: 'error', progress: null, error: action.error } : t,
      );
    case 'rate':
      return update((t) => (t.status === 'done' ? { ...t, rating: action.rating } : t));
    case 'event': {
      const turn = state.turns.find((t) => t.id === action.id);
      if (turn === undefined || !isActive(turn)) return state; // late events after Stop
      const event = action.event;
      if (event.type === 'meta') {
        return {
          conversationId: event.data.conversationId,
          turns: state.turns.map((t) =>
            t.id === action.id
              ? {
                  ...t,
                  status: 'streaming',
                  messageId: event.data.messageId,
                  graphVersion: event.data.graphVersion,
                }
              : t,
          ),
        };
      }
      return update((t) => applyEvent(t, event));
    }
  }
}

function applyEvent(turn: Turn, event: ChatEvent): Turn {
  switch (event.type) {
    case 'status':
      // A status after the answer has started would flicker over it; the contract replaces
      // the progress line "by the next status or the first delta".
      return turn.answer === '' ? { ...turn, progress: event.data.label } : turn;
    case 'tool':
      return { ...turn, tools: [...turn.tools, event.data] };
    case 'delta':
      return { ...turn, answer: turn.answer + event.data.text, progress: null };
    case 'focus':
      return { ...turn, focuses: [...turn.focuses, event.data] };
    case 'suggestions':
      return { ...turn, suggestions: event.data.items.slice(0, 3) };
    case 'done':
      return {
        ...turn,
        progress: null,
        status: event.data.stopReason === 'cancelled' ? 'stopped' : 'done',
        stopReason: event.data.stopReason,
      };
    case 'error':
      return { ...turn, status: 'error', progress: null, error: event.data };
    case 'meta':
      return turn; // handled by the reducer (it also sets the conversation id)
  }
}

/** Turns whose question and answer go back to the model as history. */
export function historyOf(turns: readonly Turn[], before: string) {
  const end = turns.findIndex((t) => t.id === before);
  return (end === -1 ? turns : turns.slice(0, end))
    .filter((t) => t.status === 'done' || t.status === 'stopped')
    .map((t) => ({ question: t.question, answer: t.answer }));
}

/** User-facing text for an error (contract 6.4). */
export function errorText(error: ChatError, now = Date.now(), until: number | null = null): string {
  switch (error.code) {
    case 'bad_request':
      return "Couldn't send that message.";
    case 'too_long':
      return 'That message is too long.';
    case 'rate_limited': {
      const seconds =
        until === null ? (error.retryAfterSeconds ?? null) : Math.ceil((until - now) / 1000);
      return seconds !== null && seconds > 0
        ? `Too many questions; try again in ${seconds} s.`
        : 'Too many questions; try again shortly.';
    }
    case 'over_budget':
      return 'The chat is currently unavailable. Please try again later.';
    case 'locked_out':
      return 'Chat is locked for 24 hours after repeated off-topic questions.';
    case 'upstream':
      return "The model didn't answer.";
    case 'network':
      return error.message;
    case 'internal':
      return 'Something went wrong.';
  }
}

/** Errors that a Retry button can help with. */
export const canRetry = (error: ChatError) =>
  error.code !== 'bad_request' &&
  error.code !== 'too_long' &&
  error.code !== 'over_budget' &&
  error.code !== 'locked_out';
