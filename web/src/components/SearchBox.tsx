import { type KeyboardEvent, type Ref, useId, useMemo, useState } from 'react';
import { type SearchIndex, searchNodes } from '../graph/search';

type Props = {
  index: SearchIndex;
  colourOf: (id: string) => string;
  onSelect: (id: string) => void;
  /** Lets the parent return focus here when the details panel closes. */
  inputRef?: Ref<HTMLInputElement>;
  /** Accessible name (visually hidden) and placeholder; default: searching for an artist. */
  label?: string;
  placeholder?: string;
  autoFocus?: boolean;
};

/**
 * ARIA 1.2 combobox (input + listbox). Focus stays in the input; the highlighted option is
 * exposed with aria-activedescendant. This is also the keyboard/screen-reader route into the
 * graph, which is otherwise a canvas.
 */
export function SearchBox({
  index,
  colourOf,
  onSelect,
  inputRef,
  label = 'Search artists',
  placeholder = 'Search artists…',
  autoFocus = false,
}: Props) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const results = useMemo(() => searchNodes(index, query), [index, query]);
  const listId = useId();
  const optionId = (i: number) => `${listId}-opt-${i}`;

  const choose = (id: string) => {
    onSelect(id);
    setQuery('');
    setOpen(false);
    setActive(-1);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    switch (e.key) {
      case 'ArrowDown':
      case 'ArrowUp': {
        e.preventDefault();
        setOpen(true);
        const step = e.key === 'ArrowDown' ? 1 : -1;
        setActive((i) => Math.max(0, Math.min(results.length - 1, i + step)));
        break;
      }
      case 'Enter': {
        const pick = results[active] ?? (query ? results[0] : undefined);
        if (open && pick) {
          e.preventDefault();
          choose(pick.id);
        }
        break;
      }
      case 'Escape':
        // Handle it here (and stop it reaching the page) only if there is something to close.
        if (open || query) {
          e.stopPropagation();
          if (open) setOpen(false);
          else setQuery('');
          setActive(-1);
        }
        break;
    }
  };

  const showList = open && (results.length > 0 || query !== '');

  return (
    // z-20 makes the whole box (input and results) one layer above the buttons beneath it, which
    // use backdrop-blur: WebKit paints those over a plain sibling's z-index, so be explicit.
    <div className="relative z-20">
      <label htmlFor={`${listId}-input`} className="sr-only">
        {label}
      </label>
      <input
        id={`${listId}-input`}
        ref={inputRef}
        type="search"
        role="combobox"
        autoComplete="off"
        spellCheck={false}
        placeholder={placeholder}
        autoFocus={autoFocus}
        aria-expanded={showList}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showList && active >= 0 ? optionId(active) : undefined}
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
          setActive(-1);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={onKeyDown}
        className="w-full rounded-lg border border-border bg-surface/95 px-3 py-2 text-sm shadow-lg backdrop-blur placeholder:text-muted focus-visible:outline-2 focus-visible:outline-accent"
      />
      <ul
        id={listId}
        role="listbox"
        aria-label="Artists"
        hidden={!showList}
        className="absolute inset-x-0 top-full z-20 mt-1 max-h-80 transform-gpu overflow-y-auto rounded-lg border border-border bg-surface py-1 shadow-xl"
      >
        {results.length === 0 && (
          <li role="presentation" className="px-3 py-2 text-sm text-muted">
            No artists match “{query}”
          </li>
        )}
        {results.map((r, i) => (
          <li
            key={r.id}
            id={optionId(i)}
            role="option"
            aria-selected={i === active}
            // mousedown would blur the input (closing the list) before click fires
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => choose(r.id)}
            onMouseEnter={() => setActive(i)}
            className={`flex cursor-pointer items-center gap-2 px-3 py-1.5 text-sm ${i === active ? 'bg-border' : ''}`}
          >
            <span
              aria-hidden
              className="size-2 shrink-0 rounded-full"
              style={{ background: colourOf(r.id) }}
            />
            <span className="truncate">{r.label}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
