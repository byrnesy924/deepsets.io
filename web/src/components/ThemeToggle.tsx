import type { ThemeName } from '../graph/style';

type Props = { theme: ThemeName; onToggle: () => void };

/** Sun/moon button. The label names the action (the theme you'll get), not the current state. */
export function ThemeToggle({ theme, onToggle }: Props) {
  const next = theme === 'dark' ? 'light' : 'dark';
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={`Switch to ${next} theme`}
      title={`Switch to ${next} theme`}
      className="grid size-8 place-items-center rounded-md pointer-coarse:-my-1.5 pointer-coarse:size-11 text-muted hover:bg-border hover:text-fg focus-visible:outline-2 focus-visible:outline-accent"
    >
      <svg
        aria-hidden
        viewBox="0 0 16 16"
        className="size-4"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
      >
        {theme === 'dark' ? (
          // Sun: switch to light.
          <>
            <circle cx="8" cy="8" r="3" />
            <path d="M8 1.5v1.5M8 13v1.5M1.5 8H3M13 8h1.5M3.4 3.4l1 1M11.6 11.6l1 1M3.4 12.6l1-1M11.6 4.4l1-1" />
          </>
        ) : (
          // Moon: switch to dark.
          <path d="M13.5 9.5A5.5 5.5 0 0 1 6.5 2.5a5.5 5.5 0 1 0 7 7z" strokeLinejoin="round" />
        )}
      </svg>
    </button>
  );
}
