// The edge plays response (contract part 5, "Edge plays"). Validated at the boundary like the graph.
import * as v from 'valibot';

const edgeRef = v.object({
  type: v.picklist(['played', 'remixed', 'collab', 'b2b']),
  source: v.string(),
  target: v.string(),
});

const play = v.object({
  date: v.string(),
  dj: v.array(v.string()),
  artist: v.string(),
  track: v.string(),
  remixer: v.nullish(v.string()),
  position: v.nullish(v.number()),
  setKey: v.nullish(v.string()),
});

export const edgePlaysSchema = v.object({
  graphVersion: v.string(),
  edge: edgeRef,
  total: v.number(),
  plays: v.array(play),
  nextCursor: v.nullish(v.string()),
});

/** `POST /edges/plays:batch`: one result per requested edge, in order. */
export const batchPlaysSchema = v.object({ results: v.array(edgePlaysSchema) });

export type EdgeRef = v.InferOutput<typeof edgeRef>;
export type Play = v.InferOutput<typeof play>;
export type EdgePlays = v.InferOutput<typeof edgePlaysSchema>;
