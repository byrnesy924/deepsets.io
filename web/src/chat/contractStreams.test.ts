// Cross-language contract test (contract 6.6 #13): the back end's harness writes the streams it
// produces to docs/contract/chat-streams/*.sse (tests/test_chat_harness.py); here each one goes
// through the front end's real SSE parser and event validator. If either side changes the event
// format, one of the two test suites fails.
import { describe, expect, it } from 'vitest';
import { type ChatEvent, toChatEvent } from './events';
import { createSseParser } from './sse';

const streams = import.meta.glob('../../../docs/contract/chat-streams/*.sse', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>;

function parse(text: string): ChatEvent[] {
  const parsed: ChatEvent[] = [];
  const parser = createSseParser((message) => {
    const event = toChatEvent(message); // throws ChatProtocolError on a malformed known event
    if (event !== null) parsed.push(event);
  });
  parser.push(text);
  parser.end();
  return parsed;
}

describe('back-end chat streams', () => {
  const entries = Object.entries(streams);

  it('finds the fixtures', () => {
    expect(entries.length).toBeGreaterThan(0);
  });

  it.each(entries)('%s passes the event validator and the ordering rules', (_path, text) => {
    const events = parse(text);
    const types = events.map((e) => e.type);
    expect(types[0]).toBe('meta');
    const closing = types.filter((t) => t === 'done' || t === 'error');
    expect(closing).toHaveLength(1);
    expect(['done', 'error']).toContain(types.at(-1));
  });
});
