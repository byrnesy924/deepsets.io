import type { BrGraph } from './buildGraph';

export type Relation = 'played' | 'playedBy' | 'remixed' | 'remixedBy' | 'collab' | 'b2b';

/** Display order and wording, from the selected artist's point of view. */
export const RELATIONS: readonly { relation: Relation; label: string }[] = [
  { relation: 'played', label: 'Played' },
  { relation: 'playedBy', label: 'Played by' },
  { relation: 'remixed', label: 'Remixed' },
  { relation: 'remixedBy', label: 'Remixed by' },
  { relation: 'collab', label: 'Collaborated with' },
  { relation: 'b2b', label: 'Back to back with' },
];

export type Neighbour = {
  id: string;
  label: string;
  weight: number;
  /** The link's key in the graph. */
  edge: string;
};
export type NeighbourGroup = { relation: Relation; label: string; items: Neighbour[] };

/**
 * Neighbours of `id` grouped by relation. Direction matters: an outgoing `played` edge means
 * this artist (as DJ) played the other; an incoming one means the other played them.
 * Empty groups are omitted; items are sorted by weight (desc), then name.
 */
export function neighbourGroups(graph: BrGraph, id: string): NeighbourGroup[] {
  const byRelation = new Map<Relation, Neighbour[]>();
  const add = (relation: Relation, other: string, weight: number, edge: string) => {
    const list = byRelation.get(relation) ?? [];
    list.push({ id: other, label: graph.getNodeAttribute(other, 'label'), weight, edge });
    byRelation.set(relation, list);
  };

  graph.forEachOutEdge(id, (e, a, _s, target) =>
    add(a.kind === 'played' ? 'played' : 'remixed', target, a.weight, e),
  );
  graph.forEachInEdge(id, (e, a, source) =>
    add(a.kind === 'played' ? 'playedBy' : 'remixedBy', source, a.weight, e),
  );
  graph.forEachUndirectedEdge(id, (e, a, source, target) =>
    add(a.kind === 'b2b' ? 'b2b' : 'collab', source === id ? target : source, a.weight, e),
  );

  return RELATIONS.flatMap(({ relation, label }) => {
    const items = byRelation.get(relation);
    if (!items) return [];
    items.sort((x, y) => y.weight - x.weight || x.label.localeCompare(y.label));
    return [{ relation, label, items }];
  });
}
