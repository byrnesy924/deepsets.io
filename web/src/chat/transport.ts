// How a chat turn reaches the back end. `ChatTransport` is the seam (like GraphSource): the real
// one POSTs to the API; the dev mock (mockTransport.ts) plays recorded streams. Both return a
// standard Response, so everything after this point is the same code.
import {
  type ChatError,
  type ChatEvent,
  ChatProtocolError,
  parseErrorBody,
  toChatEvent,
} from './events';
import { createSseParser } from './sse';

export type ChatRole = 'user' | 'assistant';
export type ChatMessage = { role: ChatRole; content: string };

export type ChatContext = {
  graphVersion: string;
  selectedNode: string | null;
  island: number | null;
  filter: { types: string[]; minWeight: number } | null;
  path: { from: string; to: string; nodes: string[] } | null;
  /** Sent only while a link's songs are open. */
  selectedEdge?: { type: string; source: string; target: string };
};

export type ChatRequest = {
  clientRequestId: string;
  conversationId: string | null;
  messages: ChatMessage[];
  context: ChatContext;
};

export type FeedbackRequest = {
  conversationId: string;
  messageId: string;
  rating: 'up' | 'down';
  question: string;
  answer: string;
};

export type ChatTransport = {
  send(request: ChatRequest, signal: AbortSignal): Promise<Response>;
  feedback(request: FeedbackRequest): Promise<Response>;
};

/** POSTs to `<baseUrl>/chat` and `<baseUrl>/chat/feedback` (baseUrl ends in /api/v1). */
export function createFetchTransport(baseUrl: string): ChatTransport {
  const post = (path: string, body: unknown, signal?: AbortSignal) =>
    fetch(`${baseUrl.replace(/\/$/, '')}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(body),
      signal,
    });
  return {
    send: (request, signal) => post('/chat', request, signal),
    feedback: (request) => post('/chat/feedback', request),
  };
}

/** A turn that failed; carries the contract error to show. */
export class ChatFailure extends Error {
  override name = 'ChatFailure';
  constructor(readonly error: ChatError) {
    super(error.message);
  }
}

const NETWORK: ChatError = { code: 'network', message: 'Lost the connection.' };

/**
 * Sends one turn and calls `onEvent` for every known event, in order. Resolves after the
 * closing `done` / `error` event. Throws ChatFailure for an HTTP error, a broken stream or a
 * contract violation, and rethrows the AbortError when `signal` aborts.
 */
export async function streamChat(
  transport: ChatTransport,
  request: ChatRequest,
  signal: AbortSignal,
  onEvent: (event: ChatEvent) => void,
): Promise<void> {
  let response: Response;
  try {
    response = await transport.send(request, signal);
  } catch (e) {
    if (signal.aborted) throw e;
    throw new ChatFailure(NETWORK);
  }
  if (!response.ok) throw new ChatFailure(await httpError(response));
  if (response.body === null) throw new ChatFailure(NETWORK);

  let finished = false;
  let failure: ChatError | null = null;
  const parser = createSseParser((message) => {
    if (finished) return; // nothing is valid after the closing event
    const event = toChatEvent(message);
    if (event === null) return;
    onEvent(event);
    if (event.type === 'done') finished = true;
    if (event.type === 'error') {
      finished = true;
      failure = event.data;
    }
  });

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  try {
    while (!finished) {
      const { done, value } = await reader.read();
      if (done) break;
      parser.push(value);
    }
  } catch (e) {
    if (signal.aborted) throw e;
    if (e instanceof ChatProtocolError) {
      console.error(e);
      throw new ChatFailure({ code: 'internal', message: e.message });
    }
    throw new ChatFailure(NETWORK);
  } finally {
    parser.end();
    reader.cancel().catch(() => {}); // release the connection once we stop reading
  }
  if (failure !== null) throw new ChatFailure(failure);
  if (!finished) throw new ChatFailure({ code: 'network', message: 'The answer was cut off.' });
}

async function httpError(response: Response): Promise<ChatError> {
  let body: ChatError | null = null;
  try {
    body = parseErrorBody(await response.json());
  } catch {
    // not JSON: fall through to a code from the status
  }
  const retryAfter = Number(response.headers.get('Retry-After'));
  const retryAfterSeconds =
    Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : body?.retryAfterSeconds;
  const fallback: ChatError = {
    code:
      response.status === 413
        ? 'too_long'
        : response.status === 429
          ? 'rate_limited'
          : response.status === 503
            ? 'over_budget'
            : response.status === 502
              ? 'upstream'
              : response.status < 500
                ? 'bad_request'
                : 'internal',
    message: `HTTP ${response.status}`,
  };
  const error = body ?? fallback;
  return retryAfterSeconds === undefined ? error : { ...error, retryAfterSeconds };
}
