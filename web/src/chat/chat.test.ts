import { describe, expect, it } from 'vitest';
import { buildGraph } from '../graph/buildGraph';
import { pathThrough } from '../graph/paths';
import { NO_FILTER } from '../graph/filters';
import { samplePayload } from '../testing/sampleGraph';
import { type ChatEvent, ChatProtocolError, toChatEvent } from './events';
import { parseLinkTarget } from './links';
import { parseInline, parseMarkdown } from './markdown';
import { SCENARIOS } from './mockStreams';
import { createMockTransport } from './mockTransport';
import { MAX_CHARS, MAX_MESSAGES, buildMessages } from './request';
import { type SseMessage, createSseParser } from './sse';
import { INITIAL_CHAT, canRetry, chatReducer, errorText, historyOf } from './state';
import { ChatFailure, type ChatRequest, type ChatTransport, streamChat } from './transport';

const parseAll = (chunks: string[]) => {
  const out: SseMessage[] = [];
  const parser = createSseParser((m) => out.push(m));
  for (const c of chunks) parser.push(c);
  parser.end();
  return out;
};

describe('SSE parser', () => {
  it('handles chunks split anywhere, CRLF, comments and multi-line data', () => {
    const text = 'event: a\r\ndata: {"x":1}\r\n\r\n: ping\n\nevent: b\ndata: one\ndata: two\n\n';
    const whole = parseAll([text]);
    expect(whole).toEqual([
      { event: 'a', data: '{"x":1}' },
      { event: 'b', data: 'one\ntwo' },
    ]);
    // Every possible split point gives the same events.
    for (let i = 1; i < text.length; i++) {
      expect(parseAll([text.slice(0, i), text.slice(i)])).toEqual(whole);
    }
  });

  it('drops an event without its closing blank line', () => {
    expect(parseAll(['event: a\ndata: 1\n'])).toEqual([]);
  });
});

describe('events', () => {
  it('ignores unknown types and rejects malformed known ones', () => {
    expect(toChatEvent({ event: 'future', data: '{}' })).toBeNull();
    expect(toChatEvent({ event: 'delta', data: '{"text":"hi"}' })).toEqual({
      type: 'delta',
      data: { text: 'hi' },
    });
    expect(() => toChatEvent({ event: 'delta', data: '{"txt":1}' })).toThrow(ChatProtocolError);
    expect(() => toChatEvent({ event: 'done', data: 'nope' })).toThrow(ChatProtocolError);
  });

  it('every recorded stream is valid and ends with exactly one done or error', () => {
    for (const [name, scenario] of Object.entries(SCENARIOS)) {
      if (scenario.status !== undefined) continue;
      const events = parseAll([scenario.body.replaceAll(/\{\{\w+\}\}/g, 'x')])
        .map(toChatEvent)
        .filter((e): e is ChatEvent => e !== null);
      expect(events[0]?.type, name).toBe('meta');
      const closing = events.filter((e) => e.type === 'done' || e.type === 'error');
      expect(closing, name).toHaveLength(1);
      expect(events.at(-1), name).toBe(closing[0]);
    }
  });
});

const request = (question: string): ChatRequest => ({
  clientRequestId: 'r1',
  conversationId: null,
  messages: [{ role: 'user', content: question }],
  context: { graphVersion: 'v1', selectedNode: null, island: null, filter: null, path: null },
});

async function collect(
  transport: ChatTransport,
  question: string,
  signal = new AbortController().signal,
) {
  const events: ChatEvent[] = [];
  let failure: ChatFailure | null = null;
  try {
    await streamChat(transport, request(question), signal, (e) => events.push(e));
  } catch (e) {
    if (!(e instanceof ChatFailure)) throw e;
    failure = e;
  }
  return { events, failure };
}

const fromBody = (body: string, init?: ResponseInit): ChatTransport => ({
  send: async () => new Response(body, init),
  feedback: async () => new Response(null, { status: 204 }),
});

describe('streamChat', () => {
  const mock = createMockTransport({ delayMs: 0 });

  it('plays a full answer through the mock (byte chunks split "ö")', async () => {
    const { events, failure } = await collect(mock, 'how do they connect?');
    expect(failure).toBeNull();
    expect(events[0]).toMatchObject({ type: 'meta', data: { graphVersion: 'v1' } });
    const text = events.flatMap((e) => (e.type === 'delta' ? [e.data.text] : [])).join('');
    expect(text).toContain('[Björk](node:Bj%C3%B6rk)');
    expect(events.at(-1)?.type).toBe('done');
  });

  it('turns an HTTP error into a contract error with Retry-After', async () => {
    const { failure } = await collect(mock, 'are you busy?');
    expect(failure?.error).toEqual({
      code: 'rate_limited',
      message: 'Too many requests',
      retryAfterSeconds: 5,
    });
  });

  it('passes a lockout on as locked_out', async () => {
    const { failure } = await collect(mock, 'something off topic');
    expect(failure?.error).toMatchObject({ code: 'locked_out', retryAfterSeconds: 86400 });
  });

  it('maps a non-JSON error body by status', async () => {
    const { failure } = await collect(fromBody('<html>', { status: 503 }), 'q');
    expect(failure?.error.code).toBe('over_budget');
  });

  it('keeps the partial answer and fails on an error event', async () => {
    const { events, failure } = await collect(mock, 'make it fail');
    expect(events.some((e) => e.type === 'delta')).toBe(true);
    expect(failure?.error.code).toBe('upstream');
  });

  it('reports a stream cut before done', async () => {
    const body = 'event: meta\ndata: {"conversationId":"c","messageId":"m","graphVersion":"v"}\n\n';
    const { failure } = await collect(fromBody(body), 'q');
    expect(failure?.error.code).toBe('network');
  });

  it('reports a malformed event as internal', async () => {
    const { failure } = await collect(fromBody('event: delta\ndata: oops\n\n'), 'q');
    expect(failure?.error.code).toBe('internal');
  });

  it('rethrows the abort, not a ChatFailure', async () => {
    const controller = new AbortController();
    const slow = createMockTransport({ delayMs: 5 });
    const run = streamChat(slow, request('a long one'), controller.signal, () => {
      controller.abort();
    });
    await expect(run).rejects.not.toBeInstanceOf(ChatFailure);
  });
});

describe('chat reducer', () => {
  const event = (id: string, e: ChatEvent) => ({ type: 'event' as const, id, event: e });

  it('runs a turn pending -> streaming -> done', () => {
    let s = chatReducer(INITIAL_CHAT, { type: 'send', id: 't1', question: 'q' });
    expect(s.turns[0]?.status).toBe('pending');
    s = chatReducer(
      s,
      event('t1', {
        type: 'meta',
        data: { conversationId: 'c1', messageId: 'm1', graphVersion: 'v' },
      }),
    );
    expect(s.conversationId).toBe('c1');
    s = chatReducer(s, event('t1', { type: 'status', data: { label: 'Looking' } }));
    expect(s.turns[0]?.progress).toBe('Looking');
    s = chatReducer(s, event('t1', { type: 'delta', data: { text: 'Hi' } }));
    s = chatReducer(s, event('t1', { type: 'status', data: { label: 'Late' } }));
    expect(s.turns[0]).toMatchObject({ status: 'streaming', answer: 'Hi', progress: null });
    s = chatReducer(s, event('t1', { type: 'done', data: { stopReason: 'end' } }));
    expect(s.turns[0]?.status).toBe('done');
    s = chatReducer(s, { type: 'rate', id: 't1', rating: 'up' });
    expect(s.turns[0]?.rating).toBe('up');
  });

  it('ignores events after Stop and resets a turn on retry', () => {
    let s = chatReducer(INITIAL_CHAT, { type: 'send', id: 't1', question: 'q' });
    s = chatReducer(s, event('t1', { type: 'delta', data: { text: 'part' } }));
    s = chatReducer(s, { type: 'stop', id: 't1' });
    s = chatReducer(s, event('t1', { type: 'delta', data: { text: 'more' } }));
    expect(s.turns[0]).toMatchObject({ status: 'stopped', answer: 'part' });
    s = chatReducer(s, { type: 'fail', id: 't1', error: { code: 'internal', message: '' } });
    expect(s.turns[0]?.status).toBe('stopped'); // only active turns fail
    s = chatReducer(s, { type: 'retry', id: 't1' });
    expect(s.turns[0]).toMatchObject({ id: 't1', status: 'pending', answer: '' });
  });

  it('history skips failed turns and stops before the given turn', () => {
    let s = INITIAL_CHAT;
    for (const id of ['a', 'b', 'c']) s = chatReducer(s, { type: 'send', id, question: id });
    s = chatReducer(s, event('a', { type: 'delta', data: { text: 'A' } }));
    s = chatReducer(s, event('a', { type: 'done', data: { stopReason: 'end' } }));
    s = chatReducer(s, { type: 'fail', id: 'b', error: { code: 'upstream', message: '' } });
    expect(historyOf(s.turns, 'c')).toEqual([{ question: 'a', answer: 'A' }]);
  });

  it('error text counts down a rate limit', () => {
    const error = { code: 'rate_limited' as const, message: '', retryAfterSeconds: 9 };
    expect(errorText(error, 1_000, 6_000)).toBe('Too many questions; try again in 5 s.');
  });

  it('a lockout has its own text and no retry', () => {
    const error = { code: 'locked_out' as const, message: '' };
    expect(errorText(error)).toContain('off-topic');
    expect(canRetry(error)).toBe(false);
  });
});

describe('buildMessages', () => {
  it('alternates roles and ends with the question', () => {
    const messages = buildMessages([{ question: 'q1', answer: 'a1' }], 'q2');
    expect(messages.map((m) => m.role)).toEqual(['user', 'assistant', 'user']);
    expect(messages.at(-1)?.content).toBe('q2');
  });

  it('keeps the newest whole turns within both limits', () => {
    const many = Array.from({ length: 30 }, (_, i) => ({ question: `q${i}`, answer: `a${i}` }));
    const messages = buildMessages(many, 'now');
    expect(messages.length).toBeLessThanOrEqual(MAX_MESSAGES);
    expect(messages[0]).toEqual({ role: 'user', content: 'q21' });

    const big = [
      { question: 'old', answer: 'x'.repeat(MAX_CHARS) },
      { question: 'q', answer: 'a' },
    ];
    expect(buildMessages(big, 'now').map((m) => m.content)).toEqual(['q', 'a', 'now']);
  });
});

describe('markdown subset', () => {
  it('parses paragraphs, lists, emphasis, code and links', () => {
    const blocks = parseMarkdown('Hi **bold** and *em* `c`\n\n- one\n- [two](node:Two)\n1. first');
    expect(blocks.map((b) => b.type)).toEqual(['paragraph', 'list', 'list']);
    expect(blocks[0]).toEqual({
      type: 'paragraph',
      children: [
        { type: 'text', text: 'Hi ' },
        { type: 'strong', children: [{ type: 'text', text: 'bold' }] },
        { type: 'text', text: ' and ' },
        { type: 'em', children: [{ type: 'text', text: 'em' }] },
        { type: 'text', text: ' ' },
        { type: 'code', text: 'c' },
      ],
    });
    expect(blocks[1]).toMatchObject({
      ordered: false,
      items: [[{ text: 'one' }], [{ type: 'link', href: 'node:Two' }]],
    });
    expect(blocks[2]).toMatchObject({ ordered: true });
  });

  it('keeps HTML as text, images as alt text, and unfinished syntax literal', () => {
    expect(parseInline('<img src=x onerror=alert(1)>')).toEqual([
      { type: 'text', text: '<img src=x onerror=alert(1)>' },
    ]);
    expect(parseInline('![alt](https://x/y.png)')).toEqual([{ type: 'text', text: 'alt' }]);
    expect(parseInline('**bol')).toEqual([{ type: 'text', text: '**bol' }]);
    expect(parseInline('[Ben UF')).toEqual([{ type: 'text', text: '[Ben UF' }]);
    expect(parseInline('snake_case_name')).toEqual([{ type: 'text', text: 'snake_case_name' }]);
  });
});

describe('link targets', () => {
  it('parses map schemes and percent-encoded ids', () => {
    expect(parseLinkTarget('node:Ben%20UFO')).toEqual({ kind: 'node', id: 'Ben UFO' });
    expect(parseLinkTarget('island:3')).toEqual({ kind: 'island', community: 3 });
    expect(parseLinkTarget('path:A%2CB,C')).toEqual({ kind: 'path', ids: ['A,B', 'C'] });
    expect(parseLinkTarget('https://example.com/a')).toEqual({
      kind: 'external',
      url: 'https://example.com/a',
    });
  });

  it('drops other schemes and malformed ids', () => {
    for (const href of [
      'javascript:alert(1)',
      'http://x',
      'data:text/html,x',
      '/relative',
      'node:%E0',
      'path:A',
      'island:-1',
    ]) {
      expect(parseLinkTarget(href), href).toBeNull();
    }
  });
});

describe('pathThrough', () => {
  const graph = buildGraph(samplePayload());
  it('accepts a linked walk and rejects a gap', () => {
    expect(pathThrough(graph, ['Ben UFO', 'Joy Orbison', 'Skream'], NO_FILTER)?.edges.size).toBe(3);
    expect(pathThrough(graph, ['Ben UFO', 'Skream'], NO_FILTER)).toBeNull();
    expect(pathThrough(graph, ['Ben UFO', 'Nobody'], NO_FILTER)).toBeNull();
  });
});
