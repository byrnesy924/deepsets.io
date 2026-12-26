import type { BrGraph } from './buildGraph';

export type Box = { minX: number; minY: number; maxX: number; maxY: number };

/**
 * Graph-space box around an artist and its neighbours in the same community (including the
 * node radii), i.e. its local neighbourhood on its island. Neighbours on other islands are
 * left out: including them would zoom out to half the map.
 */
export function neighbourhoodBox(graph: BrGraph, id: string): Box {
  const community = graph.getNodeAttribute(id, 'community');
  const box: Box = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
  const add = (node: string) => {
    const { x, y, size } = graph.getNodeAttributes(node);
    box.minX = Math.min(box.minX, x - size);
    box.minY = Math.min(box.minY, y - size);
    box.maxX = Math.max(box.maxX, x + size);
    box.maxY = Math.max(box.maxY, y + size);
  };
  add(id);
  graph.forEachNeighbor(id, (node, attributes) => {
    if (attributes.community === community) add(node);
  });
  return box;
}

/**
 * Camera ratio that makes a box of `boxPixels` (its larger side, measured at `currentRatio`)
 * fill `fill` of the viewport's smaller side. Clamped so we never zoom out on select and never
 * zoom in absurdly far on a lone node.
 */
export function ratioToFit(
  boxPixels: number,
  viewportPixels: number,
  currentRatio: number,
  fill = 0.5,
  minRatio = 0.01,
  allowZoomOut = false,
): number {
  if (!(boxPixels > 0) || !(viewportPixels > 0)) return currentRatio;
  const ratio = currentRatio * (boxPixels / (viewportPixels * fill));
  return Math.max(minRatio, allowZoomOut ? Math.min(1, ratio) : Math.min(currentRatio, ratio));
}

/** Graph-space box around a set of artists (including their radii). */
export function nodesBox(graph: BrGraph, nodes: Iterable<string>): Box {
  const box: Box = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
  for (const node of nodes) {
    const { x, y, size } = graph.getNodeAttributes(node);
    box.minX = Math.min(box.minX, x - size);
    box.minY = Math.min(box.minY, y - size);
    box.maxX = Math.max(box.maxX, x + size);
    box.maxY = Math.max(box.maxY, y + size);
  }
  return box;
}

/** Graph-space box around a circle (an island). */
export function circleBox(x: number, y: number, radius: number): Box {
  return { minX: x - radius, minY: y - radius, maxX: x + radius, maxY: y + radius };
}

export type Rect = { left: number; top: number; width: number; height: number };

/**
 * The part of the graph container a panel doesn't cover, in container pixels, so a selection
 * can be centred where it is actually visible. Handles the details panel on the right (desktop)
 * or along the bottom (phones). On phones the search and tool buttons span the top, so with a
 * bottom sheet the free area also starts below `controls`; otherwise the selection lands behind them.
 */
export function freeArea(
  container: Rect,
  panel: Rect | null,
  gap = 12,
  controls: Rect | null = null,
): Rect {
  const full = { left: 0, top: 0, width: container.width, height: container.height };
  if (panel === null) return full;
  // A wide panel is a bottom sheet (phones); a narrow one sits on the right (desktop).
  if (panel.width >= container.width * 0.6) {
    const bottom = Math.max(0, panel.top - container.top - gap);
    const top =
      controls === null ? 0 : Math.max(0, controls.top + controls.height - container.top + gap);
    // If the two leave no room, ignore the controls: a cramped view beats none.
    if (top >= bottom) return { ...full, height: bottom };
    return { ...full, top, height: bottom - top };
  }
  return { ...full, width: Math.max(0, panel.left - container.left - gap) };
}
