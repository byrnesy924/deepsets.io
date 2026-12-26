import { type RefObject, useEffect, useMemo, useRef } from 'react';
import Sigma from 'sigma';
import {
  type BrGraph,
  type EdgeAttributes,
  type NodeAttributes,
  applyPalette,
} from '../graph/buildGraph';
import { pickCrossEdges, rankCrossEdges } from '../graph/crossEdges';
import { makeDrawNodeHover } from '../graph/drawHover';
import { edgesHoverable } from '../graph/edgeHit';
import { type EdgeFilter, filteredNodes } from '../graph/filters';
import {
  type Box,
  circleBox,
  freeArea,
  neighbourhoodBox,
  nodesBox,
  ratioToFit,
} from '../graph/focus';
import { type CrossEdgeVisibility, type View, viewReducers } from '../graph/highlight';
import { type Bundle, type Island, computeBundles, computeIslands } from '../graph/islands';
import { INTRO_END, INTRO_MS, INTRO_START, type IntroPhase } from '../graph/intro';
import type { ArtistPath } from '../graph/paths';
import type { GraphPalette } from '../graph/style';
import { drawIslandOverlay } from './islandOverlay';
import { ZoomControls } from './ZoomControls';

type Renderer = Sigma<NodeAttributes, EdgeAttributes>;

type Props = {
  graph: BrGraph;
  palette: GraphPalette;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  /** Element covering part of the canvas (the details panel), so focus centres beside it. */
  panelRef: RefObject<HTMLElement | null>;
  /** The search and tool buttons over the map's top edge: on phones, a bottom sheet's free area starts below them. */
  controlsRef?: RefObject<HTMLElement | null>;
  filter: EdgeFilter;
  /** Community picked in the island list (null: none). */
  island: number | null;
  path: ArtistPath | null;
  selectedEdge: string | null;
  /** Null when edge songs are switched off: links can't be hovered or clicked. */
  onSelectEdge: ((edge: string) => void) | null;
  /** First-visit intro: pulled back while `waiting`, swoops in when `playing`. */
  intro: IntroPhase;
};

/** Camera ratio above which cross-community edges are hidden (1 = whole graph in view; 0.2 =
 * zoomed in 5x). Communities are weak, so these edges muddy the map until you are close; even
 * then only the most specific few per on-screen artist are drawn (pickCrossEdges). Above it,
 * the overview shows island-to-island links and island labels instead. */
const ZOOMED_OUT_RATIO = 0.2;
/** Wait this long after the camera stops before recomputing which nodes are on screen. */
const SETTLE_MS = 120;
/** Share of the free view the selected artist's neighbourhood fills after a click. */
const FOCUS_FILL = 0.42;
/** Share of the free view an island or a path fills. */
const AREA_FILL = 0.8;

/** Length of the camera flight to a selected artist, path or island. */
const FLY_MS = 900;

const prefersReducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Nodes whose centre is inside the viewport (plus a small margin). */
function nodesOnScreen(renderer: Renderer, graph: BrGraph) {
  const { width, height } = renderer.getDimensions();
  const margin = 40;
  const onScreen = new Set<string>();
  graph.forEachNode((node, { x, y }) => {
    const p = renderer.graphToViewport({ x, y });
    if (p.x > -margin && p.y > -margin && p.x < width + margin && p.y < height + margin) {
      onScreen.add(node);
    }
  });
  return onScreen;
}

/** WebGL canvas. The graph is a plain mutable object: never put 10k+ nodes in React state. */
export function GraphCanvas({
  graph,
  palette,
  selectedId,
  onSelect,
  panelRef,
  controlsRef,
  filter,
  island,
  path,
  selectedEdge,
  onSelectEdge,
  intro,
}: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const rendererRef = useRef<Renderer | null>(null);
  const hasFocusedRef = useRef(false);
  const visibleNodes = useMemo(() => filteredNodes(graph, filter), [graph, filter]);
  // Everything the reducers and overlay need, read by Sigma's callbacks without re-creating it.
  const viewRef = useRef<View>({});
  viewRef.current = { path, selectedId, selectedEdge, island, filter, visibleNodes, palette };
  const hoveredEdgeRef = useRef<string | null>(null);
  const onSelectEdgeRef = useRef(onSelectEdge);
  onSelectEdgeRef.current = onSelectEdge;
  const crossEdgesRef = useRef<CrossEdgeVisibility>('none');
  const islandsRef = useRef<Island[]>([]);
  const bundlesRef = useRef<Bundle[]>([]);
  // Latest callback without re-creating Sigma when the parent re-renders.
  const onSelectRef = useRef(onSelect);
  useEffect(() => {
    onSelectRef.current = onSelect;
  }, [onSelect]);
  const introRef = useRef(intro);
  introRef.current = intro;

  const applyView = (renderer: Renderer) => {
    const { nodeReducer, edgeReducer } = viewReducers(graph, {
      ...viewRef.current,
      hoveredEdge: hoveredEdgeRef.current,
      crossEdges: crossEdgesRef.current,
    });
    renderer.setSetting('nodeReducer', nodeReducer);
    renderer.setSetting('edgeReducer', edgeReducer);
  };

  /**
   * Move the camera so `box` fills `fill` of the area the details panel leaves free, centred
   * on `centre` (default: the box centre). Zooms out only when `allowZoomOut`.
   */
  const flyTo = (
    box: Box,
    fill: number,
    allowZoomOut: boolean,
    centre?: { x: number; y: number },
  ) => {
    const renderer = rendererRef.current;
    const container = containerRef.current;
    if (!renderer || !container) return;
    // setSetting (the reducers) only schedules Sigma's processing; until it runs, coordinate
    // conversions use stale normalisation and the camera landed off-target (a 3x overshoot
    // when centring beside the panel). Process now.
    renderer.refresh();
    const focus = centre ?? { x: (box.minX + box.maxX) / 2, y: (box.minY + box.maxY) / 2 };
    // Don't use getNodeDisplayData: right after setSetting it can hold raw graph coordinates.
    // Convert graph -> viewport -> framed graph (camera space) via the public API instead.
    const position = renderer.viewportToFramedGraph(renderer.graphToViewport(focus));
    const camera = renderer.getCamera();
    const panel = panelRef.current?.getBoundingClientRect() ?? null;
    const free = freeArea(
      container.getBoundingClientRect(),
      panel,
      undefined,
      controlsRef?.current?.getBoundingClientRect() ?? null,
    );
    const p1 = renderer.graphToViewport({ x: box.minX, y: box.minY });
    const p2 = renderer.graphToViewport({ x: box.maxX, y: box.maxY });
    const { width, height } = renderer.getDimensions();
    const ratio = ratioToFit(
      Math.max(Math.abs(p2.x - p1.x), Math.abs(p2.y - p1.y)),
      Math.min(free.width, free.height),
      camera.ratio,
      fill,
      0.01,
      allowZoomOut,
    );
    // Centre on the free area, not the viewport: offset the camera by that distance in camera
    // space. Camera units per pixel come from the current camera (the mapping is linear) and
    // scale with the zoom change.
    const origin = renderer.viewportToFramedGraph({ x: 0, y: 0 });
    const unitX = renderer.viewportToFramedGraph({ x: 1, y: 0 });
    const unitY = renderer.viewportToFramedGraph({ x: 0, y: 1 });
    const scale = ratio / camera.ratio;
    const dx = (free.left + free.width / 2 - width / 2) * scale;
    const dy = (free.top + free.height / 2 - height / 2) * scale;
    const target = {
      x: position.x - (dx * (unitX.x - origin.x) + dy * (unitY.x - origin.x)),
      y: position.y - (dx * (unitX.y - origin.y) + dy * (unitY.y - origin.y)),
      ratio,
    };
    // Focus made while the renderer is brand new (opening a ?node= link): jump, don't animate. An
    // animation started this early was being cut short (camera stopped at ratio ~0.98). Every
    // later focus (a click, a link) zooms there; see the timer that sets hasFocusedRef.
    if (!hasFocusedRef.current || prefersReducedMotion()) camera.setState(target);
    else void camera.animate(target, { duration: FLY_MS });
  };

  // Create the renderer once per graph.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const initialPalette = viewRef.current.palette;
    if (initialPalette) applyPalette(graph, initialPalette);
    const renderer = new Sigma<NodeAttributes, EdgeAttributes>(graph, container, {
      labelColor: { color: initialPalette?.label ?? '#e6e8eb' },
      labelFont: 'system-ui, sans-serif',
      labelSize: 12,
      // Sizes are in graph units (set by the exporter relative to node spacing), so nodes
      // scale with zoom like map features instead of piling up as fixed-size dots.
      itemSizesReference: 'positions',
      // Nodes grow more slowly than distances when zooming in (sqrt), so artists separate.
      zoomToSizeRatioFunction: Math.sqrt,
      labelRenderedSizeThreshold: 7, // level of detail: labels only once a node is big on screen
      labelDensity: 0.07,
      defaultEdgeType: 'line',
      enableEdgeEvents: onSelectEdgeRef.current !== null,
      zIndex: true, // so the selection draws above dimmed nodes
      ...(initialPalette && { defaultDrawNodeHover: makeDrawNodeHover(initialPalette) }),
    });
    renderer.on('clickNode', ({ node }) => onSelectRef.current(node));
    renderer.on('clickStage', () => onSelectRef.current(null));
    renderer.on('enterNode', () => (container.style.cursor = 'pointer'));
    renderer.on('leaveNode', () => (container.style.cursor = ''));
    const hoverable = () =>
      edgesHoverable(renderer.getCamera().ratio, ZOOMED_OUT_RATIO, viewRef.current);
    renderer.on('enterEdge', ({ edge }) => {
      if (!hoverable()) return;
      hoveredEdgeRef.current = edge;
      container.style.cursor = 'pointer';
      applyView(renderer);
    });
    renderer.on('leaveEdge', () => {
      if (hoveredEdgeRef.current === null) return;
      hoveredEdgeRef.current = null;
      container.style.cursor = '';
      applyView(renderer);
    });
    // Sigma sends clickEdge instead of clickStage, so an unclickable link counts as background.
    renderer.on('clickEdge', ({ edge }) => {
      if (hoverable()) onSelectEdgeRef.current?.(edge);
      else onSelectRef.current(null);
    });
    rendererRef.current = renderer;
    hasFocusedRef.current = false;
    // A deep-link focus runs in this same effect flush (jumps); once it has, animate.
    const focusTimer = setTimeout(() => (hasFocusedRef.current = true), 300);
    // First visit: start pulled back; the intro effect below swoops in once the visitor presses
    // "Explore the graph" (immediately, if they already did while the graph was loading).
    if (introRef.current !== 'skip') renderer.getCamera().setState(INTRO_START);
    // Level of detail for cross-community edges. Zoomed out: none (applied at once when the
    // threshold is crossed). Zoomed in: those touching on-screen nodes, recomputed once the
    // camera settles so panning stays smooth.
    const ranked = rankCrossEdges(graph);
    const updateCrossEdges = () => {
      crossEdgesRef.current =
        renderer.getCamera().ratio > ZOOMED_OUT_RATIO
          ? 'none'
          : pickCrossEdges(ranked, nodesOnScreen(renderer, graph));
      applyView(renderer);
    };
    updateCrossEdges();
    let settleTimer: ReturnType<typeof setTimeout> | undefined;
    renderer.getCamera().on('updated', ({ ratio }) => {
      clearTimeout(settleTimer);
      if (ratio > ZOOMED_OUT_RATIO) {
        if (crossEdgesRef.current !== 'none') updateCrossEdges();
        return;
      }
      settleTimer = setTimeout(updateCrossEdges, SETTLE_MS);
    });
    // Overview layer: island-to-island links (above edges) and island labels (above labels).
    const bundleContext = renderer
      .createCanvas('islandBundles', { afterLayer: 'edges' })
      .getContext('2d');
    const labelContext = renderer
      .createCanvas('islandLabels', { afterLayer: 'labels' })
      .getContext('2d');
    islandsRef.current = computeIslands(graph);
    if (bundleContext && labelContext) {
      renderer.on('afterRender', () => {
        const view = viewRef.current;
        const overview =
          renderer.getCamera().ratio > ZOOMED_OUT_RATIO &&
          (view.selectedId ?? null) === null &&
          (view.path ?? null) === null &&
          (view.selectedEdge ?? null) === null;
        drawIslandOverlay(
          renderer,
          { bundles: bundleContext, labels: labelContext },
          islandsRef.current,
          bundlesRef.current,
          {
            showBundles: overview && (view.island ?? null) === null,
            showLabels: overview,
            palette: view.palette ?? initialPalette ?? palette,
          },
        );
      });
    }
    // Dev-only handle for debugging in the console and probing in tests; stripped from builds.
    if (import.meta.env.DEV) Object.assign(window, { __sigma: renderer });
    return () => {
      clearTimeout(focusTimer);
      clearTimeout(settleTimer);
      rendererRef.current = null;
      renderer.kill(); // frees the WebGL contexts and listeners
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per graph; the rest is in refs
  }, [graph]);

  // Intro: the map spirals in from far out (runs after the renderer effect above).
  useEffect(() => {
    if (intro !== 'playing') return;
    const camera = rendererRef.current?.getCamera();
    if (!camera) return;
    if (prefersReducedMotion()) camera.setState(INTRO_END);
    else void camera.animate(INTRO_END, { duration: INTRO_MS, easing: 'quadraticOut' });
  }, [graph, intro]);

  // Island-to-island links follow the link filter.
  useEffect(() => {
    bundlesRef.current = computeBundles(graph, 40, filter);
    rendererRef.current?.refresh();
  }, [graph, filter]);

  // Theme change: recolour in place (camera and selection kept).
  const paletteRef = useRef(palette);
  useEffect(() => {
    if (paletteRef.current === palette) return;
    paletteRef.current = palette;
    const renderer = rendererRef.current;
    if (!renderer) return;
    applyPalette(graph, palette);
    renderer.setSetting('labelColor', { color: palette.label });
    renderer.setSetting('defaultDrawNodeHover', makeDrawNodeHover(palette));
    applyView(renderer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- applyView reads refs only
  }, [graph, palette]);

  // Restyle whenever the view changes (graph data untouched).
  useEffect(() => {
    hoveredEdgeRef.current = null;
    const renderer = rendererRef.current;
    if (renderer) applyView(renderer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- applyView reads refs only
  }, [graph, selectedId, selectedEdge, filter, visibleNodes, island, path]);

  // Camera: a new selection zooms to its neighbourhood...
  useEffect(() => {
    if (selectedId === null || !graph.hasNode(selectedId)) return;
    const { x, y } = graph.getNodeAttributes(selectedId);
    flyTo(neighbourhoodBox(graph, selectedId), FOCUS_FILL, false, { x, y });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- flyTo reads refs only
  }, [graph, selectedId]);

  // ...a path shows all of it (zooming out if needed)...
  useEffect(() => {
    if (path === null) return;
    flyTo(nodesBox(graph, path.nodes), AREA_FILL, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- flyTo reads refs only
  }, [graph, path]);

  // ...and a picked island fills the view.
  useEffect(() => {
    if (island === null) return;
    const target = islandsRef.current.find((i) => i.community === island);
    if (target) flyTo(circleBox(target.x, target.y, target.radius), AREA_FILL, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- flyTo reads refs only
  }, [graph, island]);

  // ...as does an open link, showing both its ends.
  useEffect(() => {
    if (selectedEdge === null || !graph.hasEdge(selectedEdge)) return;
    flyTo(nodesBox(graph, graph.extremities(selectedEdge)), AREA_FILL, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- flyTo reads refs only
  }, [graph, selectedEdge]);

  return (
    <>
      <div
        ref={containerRef}
        role="img"
        aria-label={`Network graph of ${graph.order.toLocaleString()} artists and ${graph.size.toLocaleString()} connections. Use the search box, the island list or the filters to explore it with a keyboard.`}
        className="absolute inset-0"
      />
      <ZoomControls rendererRef={rendererRef} />
    </>
  );
}
