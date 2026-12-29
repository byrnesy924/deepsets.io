import { lazy, Suspense, useState } from 'react';
import { readNodeParam } from './state/url';
import { hasSeenWelcome, markWelcomeSeen, WelcomeDialog } from './components/WelcomeDialog';
import { ErrorBoundary } from './components/ErrorBoundary';
import { StatusOverlay } from './components/StatusOverlay';
import { GRAPH_URL, SOURCE_URL } from './config';
import { toGraphLoadError } from './datasource/errors';
import { createStaticFileSource } from './datasource/staticFileSource';
import { useGraphData } from './hooks/useGraphData';
import { useTheme } from './hooks/useTheme';
import { ThemeToggle } from './components/ThemeToggle';
import type { IntroPhase } from './graph/intro';

const GraphExplorer = lazy(() => import('./components/GraphExplorer'));
const source = createStaticFileSource(GRAPH_URL); // module-level: stable across renders

export default function App() {
  const { state, retry } = useGraphData(source);
  const [theme, toggleTheme] = useTheme();
  const stats = state.status === 'ready' ? state.payload.stats : null;
  // First visit: introduction popup, then the map zooms out onto the screen. Returning
  // visitors get the zoom without the popup. A shared ?node= link skips both and opens there.
  const [intro, setIntro] = useState<IntroPhase>(() =>
    readNodeParam(window.location.search) !== null
      ? 'skip'
      : hasSeenWelcome()
        ? 'playing'
        : 'waiting',
  );
  const explore = () => {
    markWelcomeSeen();
    setIntro('playing');
  };

  return (
    <div className="flex h-dvh flex-col">
      {intro === 'waiting' && <WelcomeDialog onExplore={explore} />}
      <header className="flex items-center justify-between gap-4 border-b border-border px-4 py-2 max-sm:gap-2 max-sm:px-3">
        <h1 className="text-sm font-medium tracking-wide">Deepsets.io</h1>
        <div className="flex items-center gap-3 max-sm:gap-2">
          {stats ? (
            <p className="text-xs text-muted tabular-nums max-sm:sr-only">
              {stats.nodes.toLocaleString()} artists · {stats.edges.toLocaleString()} connections
            </p>
          ) : (
            state.status === 'loading' && (
              <span
                aria-hidden
                className="h-3 w-44 rounded bg-border motion-safe:animate-pulse max-sm:hidden"
              />
            )
          )}
          {/* AGPL section 13: people using the site over a network are offered the source. */}
          <a
            href={SOURCE_URL}
            target="_blank"
            rel="noreferrer"
            title="Source code, licensed under AGPL-3.0"
            className="text-xs text-muted underline underline-offset-2 pointer-coarse:relative pointer-coarse:before:absolute pointer-coarse:before:-inset-x-1 pointer-coarse:before:-inset-y-3.5"
          >
            Source
          </a>
          <a
            href="https://buymeacoffee.com/ben_byrnes"
            target="_blank"
            rel="noopener noreferrer"
            className="rounded-md border-2 border-[#ffdd00] bg-bmc px-2.5 py-0.5 text-xs font-medium whitespace-nowrap text-black hover:brightness-110 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent pointer-coarse:relative pointer-coarse:before:absolute pointer-coarse:before:-inset-y-2 pointer-coarse:before:inset-x-0"
          >
            <span aria-hidden>☕ </span>Buy me a coffee
          </a>
          <ThemeToggle theme={theme} onToggle={toggleTheme} />
        </div>
      </header>

      <main className="relative flex-1 overflow-hidden">
        {state.status === 'loading' && <StatusOverlay variant="loading" />}
        {state.status === 'error' && (
          <StatusOverlay
            variant="error"
            kind={state.error.kind}
            detail={state.error.message}
            onRetry={retry}
          />
        )}
        {state.status === 'ready' &&
          (state.payload.nodes.length === 0 ? (
            <StatusOverlay variant="empty" />
          ) : (
            <ErrorBoundary
              fallback={(error, reset) => {
                const e = toGraphLoadError(error);
                return (
                  <StatusOverlay
                    variant="error"
                    kind={e.kind}
                    detail={e.message}
                    onRetry={() => {
                      reset();
                      retry();
                    }}
                  />
                );
              }}
            >
              <Suspense fallback={<StatusOverlay variant="loading" />}>
                <GraphExplorer payload={state.payload} theme={theme} intro={intro} />
              </Suspense>
            </ErrorBoundary>
          ))}
      </main>
    </div>
  );
}
