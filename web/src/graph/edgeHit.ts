import type { View } from './highlight';

/**
 * Whether links can be hovered and clicked now: zoomed in, or whenever they are drawn for a
 * selection, path, island or open link. Never on the bare overview.
 */
export function edgesHoverable(ratio: number, zoomedOutRatio: number, view: View): boolean {
  return (
    ratio <= zoomedOutRatio ||
    (view.selectedId ?? null) !== null ||
    (view.path ?? null) !== null ||
    (view.island ?? null) !== null ||
    (view.selectedEdge ?? null) !== null
  );
}
