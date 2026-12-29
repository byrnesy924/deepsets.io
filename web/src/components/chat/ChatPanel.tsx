import { type KeyboardEvent, type Ref, useEffect, useId, useRef, useState } from 'react';
import type { FocusData } from '../../chat/events';
import { plainText } from '../../chat/markdown';
import { MAX_QUESTION_CHARS } from '../../chat/request';
import { type Turn, canRetry, errorText, isActive } from '../../chat/state';
import type { useChat } from '../../chat/useChat';
import { ChatMarkdown, type MapActions } from './ChatMarkdown';

type Chat = ReturnType<typeof useChat>;

type Props = {
  chat: Chat;
  map: MapActions;
  /** The loaded map's version; answers built on another version get a note. */
  graphVersion: string;
  debug: boolean;
  /** Mock streams are playing (no back end configured). */
  mocked: boolean;
  inputRef: Ref<HTMLTextAreaElement>;
  onClose: () => void;
  className?: string;
};

const STARTERS = [
  'Who is the biggest name in Hard Techno?',
  'Who is DJ Heartstring connected to?',
  "Tell me about Skream's island",
];

export function ChatPanel({
  chat,
  map,
  graphVersion,
  debug,
  mocked,
  inputRef,
  onClose,
  className = '',
}: Props) {
  const { state, send, stop } = chat;
  const headingId = useId();
  const [draft, setDraft] = useState('');
  const logRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const active = state.turns.some(isActive);
  const now = useNow(chat.blockedUntil);
  const blocked = chat.blockedUntil !== null && chat.blockedUntil > now;
  const canSend = !active && !blocked && chat.closed === null && draft.trim() !== '';

  // Follow the answer as it streams, unless the user scrolled up to read.
  useEffect(() => {
    const log = logRef.current;
    if (log !== null && stickRef.current) log.scrollTop = log.scrollHeight;
  }, [state]);
  const onScroll = () => {
    const log = logRef.current;
    if (log !== null) stickRef.current = log.scrollHeight - log.scrollTop - log.clientHeight < 32;
  };

  const submit = (text: string) => {
    const question = text.trim();
    if (question === '' || active || blocked || chat.closed !== null) return;
    stickRef.current = true;
    send(question.slice(0, MAX_QUESTION_CHARS));
    setDraft('');
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit(draft);
    }
  };
  // Escape: stop an answer in progress, else close the panel. Never clears the map selection.
  const onPanelKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key !== 'Escape') return;
    e.stopPropagation();
    if (active) stop();
    else onClose();
  };

  const last = state.turns.at(-1);
  return (
    <section
      aria-labelledby={headingId}
      onKeyDown={onPanelKeyDown}
      className={`flex w-96 flex-col overflow-hidden rounded-lg border border-border bg-surface/95 shadow-xl backdrop-blur ${className}`}
    >
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <h2 id={headingId} className="flex items-center gap-2 text-sm font-medium">
          Ask the Selector
          {mocked && (
            <span className="rounded bg-border px-1.5 py-0.5 text-[0.7rem] font-normal text-fg">
              Demo answers
            </span>
          )}
        </h2>
        <div className="flex items-center gap-1">
          {state.turns.length > 0 && (
            <button
              type="button"
              onClick={chat.clear}
              className={`${QUIET} px-1.5 text-xs pointer-coarse:-my-2 pointer-coarse:min-h-11`}
            >
              New chat
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            aria-label="Close chat"
            className={`${QUIET} p-1 pointer-coarse:-my-2 pointer-coarse:p-3.5`}
          >
            <svg
              aria-hidden
              viewBox="0 0 16 16"
              className="size-4"
              fill="none"
              stroke="currentColor"
            >
              <path d="M4 4l8 8M12 4l-8 8" strokeWidth="1.5" strokeLinecap="round" />
            </svg>
          </button>
        </div>
      </div>

      {/* role=log: new turns are appended. Not aria-live, so tokens aren't read out one by one;
          the polite region below announces progress and the finished answer instead. */}
      <div
        ref={logRef}
        role="log"
        aria-label="Conversation"
        tabIndex={0}
        onScroll={onScroll}
        className="flex-1 space-y-5 overflow-y-auto p-4 text-sm focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent"
      >
        {state.turns.length === 0 ? (
          <div className="space-y-3">
            <p className="text-muted">
              Ask about artists, how they are connected, or an island. Answers link to the map.
            </p>
            <Suggestions
              items={STARTERS}
              label="Try asking"
              onPick={submit}
              disabled={blocked || chat.closed !== null}
            />
          </div>
        ) : (
          state.turns.map((turn) => (
            <TurnView
              key={turn.id}
              turn={turn}
              chat={chat}
              map={map}
              now={now}
              debug={debug}
              stale={turn.graphVersion !== null && turn.graphVersion !== graphVersion}
              isLast={turn === last}
              onSuggestion={submit}
            />
          ))
        )}
      </div>

      <form
        className="border-t border-border p-3"
        onSubmit={(e) => {
          e.preventDefault();
          submit(draft);
        }}
      >
        {chat.closed !== null && <p className="mb-2 text-xs text-muted">{chat.closed}</p>}
        <div className="flex items-end gap-2">
          <textarea
            ref={inputRef}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKeyDown}
            maxLength={MAX_QUESTION_CHARS}
            rows={2}
            disabled={chat.closed !== null}
            aria-label="Ask the Selector a question"
            aria-describedby={`${headingId}-hint`}
            placeholder="Ask about an artist or a connection…"
            className="max-h-40 min-h-10 flex-1 resize-none rounded-md border border-border bg-bg px-2.5 py-2 text-sm placeholder:text-muted focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60"
          />
          {active ? (
            <button type="button" onClick={stop} className={`${BUTTON} border border-border`}>
              Stop
            </button>
          ) : (
            <button
              type="submit"
              disabled={!canSend}
              className={`${BUTTON} bg-accent text-bg disabled:opacity-50`}
            >
              Send
            </button>
          )}
        </div>
        <p
          id={`${headingId}-hint`}
          className="mt-1.5 flex justify-between text-[0.7rem] text-muted"
        >
          <span>Enter to send, Shift+Enter for a new line</span>
          {draft.length > MAX_QUESTION_CHARS * 0.8 && (
            <span className="tabular-nums">
              {draft.length} / {MAX_QUESTION_CHARS}
            </span>
          )}
        </p>
      </form>

      <p aria-live="polite" className="sr-only">
        {announce(last, now, chat.blockedUntil)}
      </p>
    </section>
  );
}

const QUIET =
  'rounded text-muted hover:text-fg focus-visible:outline-2 focus-visible:outline-accent';
const BUTTON =
  'rounded-md px-3 py-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent';
const CHIP =
  'rounded-full border border-border px-2.5 py-1 text-left text-xs hover:bg-border focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50';

function announce(turn: Turn | undefined, now: number, blockedUntil: number | null): string {
  if (turn === undefined) return '';
  switch (turn.status) {
    case 'pending':
    case 'streaming':
      return turn.progress ?? (turn.answer === '' ? 'Thinking…' : 'Answering…');
    case 'done':
      return `Answer: ${plainText(turn.answer)}`;
    case 'stopped':
      return 'Stopped.';
    case 'error':
      return turn.error === null ? '' : errorText(turn.error, now, blockedUntil);
  }
}

function TurnView({
  turn,
  chat,
  map,
  now,
  debug,
  stale,
  isLast,
  onSuggestion,
}: {
  turn: Turn;
  chat: Chat;
  map: MapActions;
  now: number;
  debug: boolean;
  stale: boolean;
  isLast: boolean;
  onSuggestion: (text: string) => void;
}) {
  const blocked = chat.blockedUntil !== null && chat.blockedUntil > now;
  return (
    <article className="space-y-2" aria-label={`Question: ${turn.question}`}>
      <p className="ml-auto w-fit max-w-[85%] rounded-lg rounded-br-sm bg-border px-3 py-2 break-words whitespace-pre-wrap">
        {turn.question}
      </p>

      {turn.progress !== null && (
        <p className="flex items-center gap-2 text-xs text-muted">
          <span aria-hidden className="size-1.5 rounded-full bg-accent motion-safe:animate-pulse" />
          {turn.progress}
        </p>
      )}
      {turn.status === 'pending' && turn.progress === null && (
        <p className="text-xs text-muted motion-safe:animate-pulse">Thinking…</p>
      )}
      {stale && (
        <p className="text-xs text-muted">
          This answer uses a different version of the map; some artists may not be linked.
        </p>
      )}

      {turn.answer !== '' && (
        <div className="leading-relaxed break-words">
          <ChatMarkdown text={turn.answer} map={map} />
        </div>
      )}

      {turn.status === 'stopped' && <p className="text-xs text-muted">Stopped</p>}
      {turn.stopReason === 'max_tokens' && (
        <p className="text-xs text-muted">The answer was cut short.</p>
      )}
      {turn.status === 'error' && turn.error !== null && (
        <p className="flex flex-wrap items-center gap-2 text-xs">
          <span role="img" aria-label="Error" className="text-accent">
            ⚠
          </span>
          {errorText(turn.error, now, chat.blockedUntil)}
          {canRetry(turn.error) && (
            <button
              type="button"
              onClick={() => chat.retry(turn.id)}
              disabled={blocked || chat.closed !== null || chat.state.turns.some(isActive)}
              className="rounded font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
            >
              Retry
            </button>
          )}
        </p>
      )}

      {turn.focuses.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Show on map">
          {turn.focuses.map((focus) => (
            <li key={focus.focusId}>
              <FocusChip focus={focus} map={map} />
            </li>
          ))}
        </ul>
      )}

      {turn.status === 'done' && (
        <Rating turn={turn} onRate={(rating) => chat.rate(turn.id, rating)} />
      )}
      {isLast && turn.status === 'done' && turn.suggestions.length > 0 && (
        <Suggestions
          items={turn.suggestions}
          label="Follow-up questions"
          onPick={onSuggestion}
          disabled={blocked}
        />
      )}
      {debug && turn.tools.length > 0 && <ToolLog turn={turn} />}
    </article>
  );
}

function FocusChip({ focus, map }: { focus: FocusData; map: MapActions }) {
  const ids = focus.nodeIds.filter(map.hasNode);
  const usable =
    focus.kind === 'path' ? ids.length === focus.nodeIds.length && ids.length >= 2 : ids.length > 0;
  if (!usable) return null;
  const onClick = () => {
    if (focus.kind === 'path') map.showPath(ids);
    else if (focus.kind === 'island') map.pickIsland(map.islandOf(ids[0] as string));
    else map.selectNode(ids[0] as string);
  };
  return (
    <button type="button" onClick={onClick} className={`${CHIP} flex items-center gap-1.5`}>
      <svg
        aria-hidden
        viewBox="0 0 16 16"
        className="size-3 text-accent"
        fill="none"
        stroke="currentColor"
      >
        <circle cx="8" cy="8" r="5.5" strokeWidth="1.5" />
        <circle cx="8" cy="8" r="1.5" fill="currentColor" stroke="none" />
      </svg>
      <span className="sr-only">Show on map: </span>
      {focus.label}
    </button>
  );
}

function Suggestions({
  items,
  label,
  onPick,
  disabled,
}: {
  items: readonly string[];
  label: string;
  onPick: (text: string) => void;
  disabled: boolean;
}) {
  return (
    <ul className="flex flex-col items-start gap-1.5" aria-label={label}>
      {items.map((item) => (
        <li key={item}>
          <button type="button" onClick={() => onPick(item)} disabled={disabled} className={CHIP}>
            {item}
          </button>
        </li>
      ))}
    </ul>
  );
}

function Rating({ turn, onRate }: { turn: Turn; onRate: (rating: 'up' | 'down') => void }) {
  const thumb = (rating: 'up' | 'down') => (
    <button
      type="button"
      aria-pressed={turn.rating === rating}
      aria-label={rating === 'up' ? 'Good answer' : 'Bad answer'}
      onClick={() => onRate(rating)}
      className={`${QUIET} p-1 aria-pressed:text-accent`}
    >
      <svg
        aria-hidden
        viewBox="0 0 16 16"
        className={`size-3.5 ${rating === 'down' ? 'rotate-180' : ''}`}
        fill={turn.rating === rating ? 'currentColor' : 'none'}
        stroke="currentColor"
        strokeWidth="1.3"
        strokeLinejoin="round"
      >
        <path d="M5 7l3-5c1 0 1.6.7 1.4 1.7L9 6h3.6c.8 0 1.4.8 1.2 1.6l-1.2 5c-.2.6-.7.9-1.3.9H5zM2 7h3v6.5H2z" />
      </svg>
    </button>
  );
  return (
    <div className="flex items-center gap-1">
      {thumb('up')}
      {thumb('down')}
      {turn.rating !== null && <span className="text-xs text-muted">Thanks</span>}
    </div>
  );
}

function ToolLog({ turn }: { turn: Turn }) {
  return (
    <details className="rounded border border-dashed border-border px-2 py-1 text-xs text-muted">
      <summary className="cursor-pointer">
        Tools ({turn.tools.filter((t) => t.phase === 'start').length})
      </summary>
      <ol className="mt-1 space-y-1 font-mono">
        {turn.tools.map((t, i) => (
          <li key={i} className="break-all">
            {t.phase === 'start'
              ? `▶ ${t.name} ${JSON.stringify(t.input ?? {})}`
              : `${t.ok === false ? '✗' : '✓'} ${t.name}${t.ms === undefined ? '' : ` ${t.ms} ms`}${t.summary ? ` · ${t.summary}` : ''}`}
          </li>
        ))}
      </ol>
    </details>
  );
}

/** Current time, ticking each second only while a rate-limit countdown runs. */
function useNow(until: number | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (until === null) return;
    setNow(Date.now());
    if (until <= Date.now()) return;
    const timer = setInterval(() => {
      const t = Date.now();
      setNow(t);
      if (t >= until) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [until]);
  return now;
}
