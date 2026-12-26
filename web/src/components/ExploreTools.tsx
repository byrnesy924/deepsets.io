import { type ReactNode, useId, useState } from 'react';

type Tab = 'islands' | 'filters';

// Icons stand in for the words on phones.
const ICONS = {
  islands: (
    <>
      <circle cx="5" cy="5.5" r="3" />
      <circle cx="11.5" cy="10.5" r="2.5" />
      <circle cx="4" cy="12.5" r="1.5" />
    </>
  ),
  filters: <path d="M2 4h12M4.5 8h7M7 12h2" />,
};

type Props = {
  islands: ReactNode;
  filters: ReactNode;
  /** Short status shown on the buttons: e.g. the picked island, or that filters are on. */
  islandStatus: string | null;
  filtersOn: boolean;
  /** Extra classes from the parent (GraphExplorer hides the tools behind a phone's sheet). */
  className?: string;
};

/** "Islands" and "Filters" buttons under the search box; each opens its panel (one at a time). */
export function ExploreTools({ islands, filters, islandStatus, filtersOn, className = '' }: Props) {
  const [tab, setTab] = useState<Tab | null>(null);
  const panelId = useId();
  const toggle = (next: Tab) => setTab((current) => (current === next ? null : next));

  return (
    <div
      className={`mt-2 flex max-h-[calc(100dvh-15.5rem)] flex-col overflow-hidden rounded-lg border border-border bg-surface/95 shadow-lg backdrop-blur ${tab === null ? 'max-sm:w-fit' : ''} ${className}`}
    >
      <div className="grid shrink-0 grid-cols-2 text-sm max-sm:flex">
        <TabButton
          icon={ICONS.islands}
          label="Islands"
          status={islandStatus}
          open={tab === 'islands'}
          controls={panelId}
          onClick={() => toggle('islands')}
        />
        <TabButton
          icon={ICONS.filters}
          label="Filters"
          status={filtersOn ? 'On' : null}
          open={tab === 'filters'}
          controls={panelId}
          onClick={() => toggle('filters')}
          divider
        />
      </div>
      {tab !== null && (
        <div
          id={panelId}
          role="region"
          aria-label={tab === 'islands' ? 'Islands' : 'Filters'}
          className="min-h-0 overflow-y-auto border-t border-border"
        >
          {tab === 'islands' ? islands : filters}
        </div>
      )}
    </div>
  );
}

function TabButton({
  icon,
  label,
  status,
  open,
  controls,
  onClick,
  divider = false,
}: {
  icon: ReactNode;
  label: string;
  status: string | null;
  open: boolean;
  controls: string;
  onClick: () => void;
  divider?: boolean;
}) {
  return (
    <button
      type="button"
      aria-expanded={open}
      aria-controls={open ? controls : undefined}
      onClick={onClick}
      className={`flex min-w-0 items-center justify-between gap-2 px-3 py-2 text-left max-sm:min-h-11 max-sm:min-w-11 max-sm:justify-center hover:bg-border focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent ${divider ? 'border-l border-border' : ''} ${open ? 'font-medium max-sm:bg-border max-sm:text-accent' : ''}`}
    >
      <svg
        aria-hidden
        viewBox="0 0 16 16"
        className="size-5 shrink-0 sm:hidden"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      >
        {icon}
      </svg>
      <span className="max-sm:sr-only">{label}</span>
      {status !== null && (
        <span className="truncate rounded bg-border px-1.5 py-0.5 text-xs text-fg max-sm:size-2 max-sm:shrink-0 max-sm:rounded-full max-sm:bg-accent max-sm:p-0">
          <span className="max-sm:sr-only">{status}</span>
        </span>
      )}
    </button>
  );
}
