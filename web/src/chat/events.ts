// Chat stream events (contract part 6.2), validated at the boundary like the graph payload.
// Unknown event types are ignored, so the back end can add new ones without a contract bump.
import * as v from 'valibot';
import type { SseMessage } from './sse';

export const ERROR_CODES = [
  'bad_request',
  'too_long',
  'rate_limited',
  'over_budget',
  'locked_out',
  'upstream',
  'internal',
] as const;
/** Contract codes, plus `network` (client-side: the request failed or the stream was cut). */
export type ChatErrorCode = (typeof ERROR_CODES)[number] | 'network';
export type ChatError = { code: ChatErrorCode; message: string; retryAfterSeconds?: number };

const ErrorBody = v.object({
  code: v.picklist(ERROR_CODES),
  message: v.string(),
  retryAfterSeconds: v.optional(v.pipe(v.number(), v.minValue(0))),
});

const schemas = {
  meta: v.object({ conversationId: v.string(), messageId: v.string(), graphVersion: v.string() }),
  status: v.object({ label: v.string() }),
  tool: v.object({
    callId: v.string(),
    name: v.string(),
    phase: v.picklist(['start', 'end']),
    input: v.optional(v.unknown()),
    ok: v.optional(v.boolean()),
    ms: v.optional(v.number()),
    summary: v.optional(v.string()),
  }),
  delta: v.object({ text: v.string() }),
  focus: v.object({
    focusId: v.string(),
    kind: v.picklist(['nodes', 'path', 'island']),
    nodeIds: v.array(v.string()),
    communityKey: v.optional(v.union([v.string(), v.number()])),
    label: v.string(),
  }),
  suggestions: v.object({ items: v.pipe(v.array(v.string()), v.maxLength(3)) }),
  done: v.object({
    stopReason: v.picklist(['end', 'max_tokens', 'cancelled', 'refused']),
    usage: v.optional(v.object({ inputTokens: v.number(), outputTokens: v.number() })),
  }),
  error: ErrorBody,
};

type Schemas = typeof schemas;
export type ChatEventType = keyof Schemas;
export type ChatEvent = {
  [K in ChatEventType]: { type: K; data: v.InferOutput<Schemas[K]> };
}[ChatEventType];
export type FocusData = v.InferOutput<Schemas['focus']>;
export type ToolData = v.InferOutput<Schemas['tool']>;

const isKnown = (type: string): type is ChatEventType => Object.hasOwn(schemas, type);

/** Thrown when the stream breaks the contract (bad JSON or a malformed known event). */
export class ChatProtocolError extends Error {
  override name = 'ChatProtocolError';
}

/** A validated event, or null for an event type this client doesn't know. */
export function toChatEvent(message: SseMessage): ChatEvent | null {
  if (!isKnown(message.event)) return null;
  let json: unknown;
  try {
    json = JSON.parse(message.data);
  } catch {
    throw new ChatProtocolError(`"${message.event}" event is not JSON`);
  }
  const result = v.safeParse(schemas[message.event], json);
  if (!result.success) {
    throw new ChatProtocolError(`"${message.event}" event: ${v.summarize(result.issues)}`);
  }
  return { type: message.event, data: result.output } as ChatEvent;
}

/** The `{ error: { code, message } }` body of a non-2xx response, if it has that shape. */
export function parseErrorBody(json: unknown): ChatError | null {
  const result = v.safeParse(v.object({ error: ErrorBody }), json);
  return result.success ? result.output.error : null;
}
