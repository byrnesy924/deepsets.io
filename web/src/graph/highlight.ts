import type { EdgeDisplayData, NodeDisplayData } from 'sigma/types';
import type { BrGraph, EdgeAttributes, NodeAttributes } from './buildGraph';
import { EDGE_TYPES } from './edgeTypes';
import { type EdgeFilter, NO_FILTER, edgePasses } from './filters';
import type { ArtistPath } from './paths';
import { type GraphPalette, PALETTES } from './style';

/** Above this many neighbours, labels follow Sigma's normal density rules instead of forced. */
export const FORCE_LABEL_MAX_NEIGHBOURS = 40;

/** Which cross-community edges to draw: all, none, or exactly these edge keys. */
export type CrossEdgeVisibility = 'all' | 'none' | ReadonlySet<string>;

export type Reducers = {
  nodeReducer: (node: string, data: NodeAttributes) => Partial<NodeDisplayData>;
  edgeReducer: (edge: string, data: EdgeAttributes) => Partial<EdgeDisplayData>;
};

/** Everything that changes how the graph is drawn, from strongest to weakest precedence. */
export type View = {
  /** The link whose songs are open: drawn above everything else, including a path. */
  selectedEdge?: string | null;
  /** The link under the pointer. */
  hoveredEdge?: string | null;
  /** A path between two artists: only it is drawn in full. */
  path?: ArtistPath | null;
  selectedId?: string | null;
  /** A community picked from the island list: everything else recedes. */
  island?: number | null;
  filter?: EdgeFilter;
  /** Artists with a link that passes `filter` (null: no filter, all show). */
  visibleNodes?: ReadonlySet<string> | null;
  crossEdges?: CrossEdgeVisibility;
  palette?: GraphPalette;
};

/**
 * Sigma reducers that change how nodes/edges are drawn without touching the graph data.
 *
 * - **Path:** its artists keep their colour and labels; its links are drawn bright and thick;
 *   everything else recedes.
 * - **Selection:** the artist and its neighbours keep their colour (drawn on top), everything
 *   else dims and loses its label, and only edges touching the artist are drawn, styled by
 *   type: played/remixed with arrowheads, collab/b2b ("worked together") as brighter lines.
 * - **Island:** artists outside the community dim; only links inside it are drawn.
 * - **Otherwise:** edges inside islands show; edges between communities follow `crossEdges`
 *   (level of detail): 'none' when zoomed out, or the set picked by `pickCrossEdges`.
 *
 * The link filter applies throughout: failing links are hidden, and with no selection or path,
 * artists without a passing link are hidden too.
 */
export function viewReducers(graph: BrGraph, view: View): Reducers {
  const base = baseReducers(graph, view);
  const hovered = view.hoveredEdge ?? null;
  if (hovered === null) return base;
  const colour = (view.palette ?? PALETTES.dark).workedTogetherEdge;
  return {
    nodeReducer: base.nodeReducer,
    edgeReducer: (edge, data) => {
      const drawn = base.edgeReducer(edge, data);
      if (edge !== hovered || drawn.hidden) return drawn;
      return { ...drawn, color: colour, size: (drawn.size ?? data.size) * 2, zIndex: 3 };
    },
  };
}

function baseReducers(graph: BrGraph, view: View): Reducers {
  const palette = view.palette ?? PALETTES.dark;
  const filter = view.filter ?? NO_FILTER;
  const crossEdges = view.crossEdges ?? 'all';
  const dim = (data: NodeAttributes) => ({
    ...data,
    color: palette.dimmedNode,
    label: null,
    zIndex: 0,
  });
  const styleLink = (data: EdgeAttributes, bright: boolean, scale: number) => {
    const directed = EDGE_TYPES[data.kind].directed;
    return {
      ...data,
      hidden: false, // cross-community links of a selection or path always show
      color: bright || !directed ? palette.workedTogetherEdge : palette.selectedEdge,
      size: data.size * scale,
      type: directed ? 'arrow' : 'line',
      zIndex: directed ? 1 : 2,
    };
  };

  const selectedEdge = view.selectedEdge ?? null;
  if (selectedEdge !== null && graph.hasEdge(selectedEdge)) {
    const ends = new Set(graph.extremities(selectedEdge));
    return {
      nodeReducer: (node, data) =>
        ends.has(node) ? { ...data, forceLabel: true, zIndex: 2 } : dim(data),
      edgeReducer: (edge, data) =>
        edge === selectedEdge ? styleLink(data, true, 3.5) : { ...data, hidden: true },
    };
  }

  const path = view.path ?? null;
  if (path !== null) {
    const onPath = new Set(path.nodes);
    return {
      nodeReducer: (node, data) =>
        onPath.has(node)
          ? { ...data, highlighted: node === path.nodes[0], forceLabel: true, zIndex: 2 }
          : dim(data),
      edgeReducer: (edge, data) =>
        path.edges.has(edge) ? styleLink(data, true, 3.5) : { ...data, hidden: true },
    };
  }

  const selectedId = view.selectedId ?? null;
  if (selectedId !== null && graph.hasNode(selectedId)) {
    const neighbours = new Set<string>();
    graph.forEachEdge(selectedId, (_edge, attributes, source, target) => {
      if (edgePasses(attributes, filter)) neighbours.add(source === selectedId ? target : source);
    });
    const forceLabels = neighbours.size <= FORCE_LABEL_MAX_NEIGHBOURS;
    return {
      nodeReducer: (node, data) => {
        if (node === selectedId) return { ...data, highlighted: true, forceLabel: true, zIndex: 2 };
        if (neighbours.has(node)) return { ...data, forceLabel: forceLabels, zIndex: 1 };
        return dim(data);
      },
      edgeReducer: (edge, data) =>
        graph.hasExtremity(edge, selectedId) && edgePasses(data, filter)
          ? styleLink(data, false, 2.5)
          : { ...data, hidden: true },
    };
  }

  const visible = view.visibleNodes ?? null;
  const island = view.island ?? null;
  if (island !== null) {
    return {
      nodeReducer: (node, data) => {
        if (data.community !== island) return dim(data);
        return visible === null || visible.has(node) ? data : { ...data, hidden: true };
      },
      edgeReducer: (edge, data) =>
        !data.crossCommunity &&
        graph.getNodeAttribute(graph.source(edge), 'community') === island &&
        edgePasses(data, filter)
          ? data
          : { ...data, hidden: true },
    };
  }

  const showCross = (edge: string): boolean => {
    if (crossEdges === 'all') return true;
    if (crossEdges === 'none') return false;
    return crossEdges.has(edge);
  };
  return {
    nodeReducer: (node, data) =>
      visible === null || visible.has(node) ? data : { ...data, hidden: true },
    edgeReducer: (edge, data) =>
      !edgePasses(data, filter) || (data.crossCommunity && !showCross(edge))
        ? { ...data, hidden: true }
        : data,
  };
}

/** Selection-only view (kept for the tests and simple callers). */
export function selectionReducers(
  graph: BrGraph,
  selectedId: string | null,
  crossEdges: CrossEdgeVisibility = 'all',
  palette: GraphPalette = PALETTES.dark,
): Reducers {
  return viewReducers(graph, { selectedId, crossEdges, palette });
}
