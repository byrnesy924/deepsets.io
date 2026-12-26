import { type ReactNode, type RefObject, useEffect } from 'react';
import type Sigma from 'sigma';
import type { EdgeAttributes, NodeAttributes } from '../graph/buildGraph';

type Props = { rendererRef: RefObject<Sigma<NodeAttributes, EdgeAttributes> | null> };

type Camera = ReturnType<Sigma['getCamera']>;
type Action = 'in' | 'out' | 'reset';

const DURATION_MS = 250;
const FACTOR = 1.5; // Sigma's default zoom step

const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Animated, or instant with reduced motion (Sigma's animations can't take a 0 duration:
 * they divide by it, and the camera ended up at NaN). */
function move(camera: Camera, action: Action): void {
  if (reducedMotion()) {
    if (action === 'reset') camera.setState({ x: 0.5, y: 0.5, ratio: 1, angle: 0 });
    else {
      const ratio = action === 'in' ? camera.ratio / FACTOR : camera.ratio * FACTOR;
      camera.setState({ ratio: camera.getBoundedRatio(ratio) });
    }
    return;
  }
  const options = { duration: DURATION_MS, factor: FACTOR };
  if (action === 'in') void camera.animatedZoom(options);
  else if (action === 'out') void camera.animatedUnzoom(options);
  else void camera.animatedReset({ duration: DURATION_MS });
}

/** True while typing, so the shortcuts don't steal "+", "-" or "0" from the search box. */
function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))
  );
}

/**
 * Zoom in, zoom out and fit-the-whole-map buttons, plus keyboard shortcuts (+, -, 0).
 * Wheel and pinch zoom already work; these make zooming discoverable and keyboard-accessible.
 */
export function ZoomControls({ rendererRef }: Props) {
  const act = (action: Action) => {
    const camera = rendererRef.current?.getCamera();
    if (camera) move(camera, action);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || isTyping(e.target)) return;
      const camera = rendererRef.current?.getCamera();
      if (!camera) return;
      if (e.key === '+' || e.key === '=') move(camera, 'in');
      else if (e.key === '-' || e.key === '_') move(camera, 'out');
      else if (e.key === '0') move(camera, 'reset');
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [rendererRef]);

  return (
    <div
      role="group"
      aria-label="Zoom"
      className="absolute bottom-3 left-3 flex flex-col overflow-hidden rounded-lg border border-border bg-surface/95 shadow-lg backdrop-blur"
    >
      <ControlButton label="Zoom in" shortcut="+" onClick={() => act('in')}>
        <path d="M8 3.5v9M3.5 8h9" />
      </ControlButton>
      <ControlButton label="Zoom out" shortcut="-" onClick={() => act('out')}>
        <path d="M3.5 8h9" />
      </ControlButton>
      <ControlButton label="Show the whole map" shortcut="0" onClick={() => act('reset')}>
        <path d="M3 6V3h3M10 3h3v3M13 10v3h-3M6 13H3v-3" />
      </ControlButton>
    </div>
  );
}

function ControlButton({
  label,
  shortcut,
  onClick,
  children,
}: {
  label: string;
  shortcut: string;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      aria-keyshortcuts={shortcut}
      title={`${label} (${shortcut})`}
      className="grid size-9 place-items-center pointer-coarse:size-11 text-muted not-last:border-b not-last:border-border hover:bg-border hover:text-fg focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent"
    >
      <svg
        aria-hidden
        viewBox="0 0 16 16"
        className="size-4"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        {children}
      </svg>
    </button>
  );
}
