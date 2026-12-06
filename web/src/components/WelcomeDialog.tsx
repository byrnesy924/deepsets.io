import { useEffect, useRef } from 'react';

/** localStorage key: set once the visitor has seen the introduction. */
export const WELCOME_KEY = 'deepsets-welcomed';

export function hasSeenWelcome(): boolean {
  try {
    return window.localStorage.getItem(WELCOME_KEY) === '1';
  } catch {
    return false; // storage blocked: show it each visit rather than never
  }
}

export function markWelcomeSeen() {
  try {
    window.localStorage.setItem(WELCOME_KEY, '1');
  } catch {
    /* private mode etc.: the popup simply shows again next visit */
  }
}

/** First-visit introduction. A native modal <dialog>: focus trap, Escape and inert page for free. */
export function WelcomeDialog({ onExplore }: { onExplore: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  return (
    <dialog
      ref={ref}
      aria-labelledby="welcome-title"
      onCancel={(e) => {
        e.preventDefault(); // Escape counts as "explore the graph"
        onExplore();
      }}
      className="m-auto w-[min(32rem,calc(100vw-2rem))] rounded-xl border border-border bg-surface p-6 text-fg shadow-2xl backdrop:bg-black/60 backdrop:backdrop-blur-sm sm:p-8"
    >
      <h2 id="welcome-title" className="text-xl font-medium tracking-wide">
        Welcome to deepsets.io!
      </h2>
      <div className="mt-4 space-y-3 text-sm leading-relaxed text-muted">
        <p>
          This is an interactive AI tool for exploring dance music. When an artist plays a DJ set, a
          connection on the graph is made between them and the artists of the songs they play.
        </p>
        <p>
          The idea: artists tend to cluster around certain sounds, genres, subcultures, and music
          movements. Explore the connections between artists, and ask our AI feature (The Selector)
          to help you explore new genres, sounds, artists, or communities.
        </p>
      </div>
      <button
        type="button"
        autoFocus
        onClick={onExplore}
        className="mt-6 w-full rounded-lg bg-accent px-4 py-2.5 text-sm font-medium text-bg hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
      >
        Explore the graph
      </button>
    </dialog>
  );
}
