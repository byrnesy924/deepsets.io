import type { BrGraph } from './buildGraph';
import { type EdgeFilter, NO_FILTER, edgePasses } from './filters';

/** A path between two artists: the artists in order, and every link used between them. */
export type ArtistPath = { nodes: string[]; edges: ReadonlySet<string> };

export type PathStep = {
  from: string;
  to: string;
  relation: string;
  /** Every passing link between the two, strongest first. */
  edges: string[];
};

/**
 * Fewest-hops path between two artists, following any link that passes `filter` in either
 * direction ("how are they connected?", not "who influenced whom"). Breadth-first, so it is the
 * shortest by number of links; ties are broken by neighbour order, which is deterministic.
 * Null if they aren't connected.
 */
export function shortestPath(
  graph: BrGraph,
  from: string,
  to: string,
  filter: EdgeFilter = NO_FILTER,
): ArtistPath | null {
  if (!graph.hasNode(from) || !graph.hasNode(to)) return null;
  const previous = new Map<string, string | null>([[from, null]]);
  let frontier = [from];
  while (frontier.length > 0 && !previous.has(to)) {
    const next: string[] = [];
    for (const node of frontier) {
      graph.forEachEdge(node, (_edge, attributes, source, target) => {
        if (!edgePasses(attributes, filter)) return;
        const other = source === node ? target : source;
        if (previous.has(other)) return;
        previous.set(other, node);
        next.push(other);
      });
    }
    frontier = next;
  }
  if (!previous.has(to)) return null;

  const nodes: string[] = [];
  for (let node: string | null = to; node !== null; node = previous.get(node) ?? null) {
    nodes.push(node);
  }
  nodes.reverse();
  const edges = new Set<string>();
  for (let i = 1; i < nodes.length; i++) {
    for (const edge of linksBetween(graph, nodes[i - 1] as string, nodes[i] as string, filter)) {
      edges.add(edge);
    }
  }
  return { nodes, edges };
}

/**
 * A given walk (e.g. from a chat answer) as a path, if every consecutive pair shares a link
 * that passes `filter`. Null otherwise: the caller falls back to `shortestPath` between its ends.
 */
export function pathThrough(
  graph: BrGraph,
  nodes: readonly string[],
  filter: EdgeFilter = NO_FILTER,
): ArtistPath | null {
  if (nodes.length < 2 || nodes.some((n) => !graph.hasNode(n))) return null;
  const edges = new Set<string>();
  for (let i = 1; i < nodes.length; i++) {
    const links = linksBetween(graph, nodes[i - 1] as string, nodes[i] as string, filter);
    if (links.length === 0) return null;
    for (const edge of links) edges.add(edge);
  }
  return { nodes: [...nodes], edges };
}

/** Every passing link between two artists, whichever way it points. */
function linksBetween(graph: BrGraph, a: string, b: string, filter: EdgeFilter): string[] {
  return [...new Set([...graph.edges(a, b), ...graph.edges(b, a)])].filter((edge) =>
    edgePasses(graph.getEdgeAttributes(edge), filter),
  );
}

/**
 * The path as readable steps, e.g. "Ben UFO played Joy Orbison". Where two artists share
 * several links, the strongest (most repeated) one names the step.
 */
export function pathSteps(
  graph: BrGraph,
  path: ArtistPath,
  filter: EdgeFilter = NO_FILTER,
): PathStep[] {
  const steps: PathStep[] = [];
  for (let i = 1; i < path.nodes.length; i++) {
    const from = path.nodes[i - 1] as string;
    const to = path.nodes[i] as string;
    const edges = linksBetween(graph, from, to, filter).sort(
      (x, y) => graph.getEdgeAttribute(y, 'weight') - graph.getEdgeAttribute(x, 'weight'),
    );
    const strongest = edges[0];
    const kind = strongest === undefined ? null : graph.getEdgeAttribute(strongest, 'kind');
    const forwards = strongest !== undefined && graph.source(strongest) === from;
    steps.push({ from, to, relation: describe(kind, forwards), edges });
  }
  return steps;
}

function describe(kind: string | null, forwards: boolean): string {
  switch (kind) {
    case 'played':
      return forwards ? 'played' : 'was played by';
    case 'remixed':
      return forwards ? 'remixed' : 'was remixed by';
    case 'collab':
      return 'collaborated with';
    case 'b2b':
      return 'played back to back with';
    default:
      return 'is linked to';
  }
}
