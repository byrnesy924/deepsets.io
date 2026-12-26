/**
 * Graph contract v1: the only shape the front end accepts from the data side.
 * Mirrors src/export_web_graph.py and docs/front_end_design.md ("1.1 Graph contract v1").
 * Change all three together and bump SCHEMA_VERSION.
 */
import * as v from 'valibot';
import { GraphLoadError } from './errors';

export const SCHEMA_VERSION = 1;
export const EDGE_TYPE_NAMES = ['played', 'remixed', 'collab', 'b2b'] as const;
export type EdgeTypeName = (typeof EDGE_TYPE_NAMES)[number];

const finite = v.pipe(v.number(), v.finite());
const count = v.pipe(v.number(), v.integer(), v.minValue(0));

const NodeSchema = v.object({
  id: v.pipe(v.string(), v.minLength(1)),
  label: v.string(),
  x: finite,
  y: finite,
  size: v.pipe(finite, v.minValue(0)),
  community: count,
  communitySize: v.pipe(count, v.minValue(1)),
  degree: count,
});

const EdgeSchema = v.object({
  source: v.string(),
  target: v.string(),
  type: v.picklist(EDGE_TYPE_NAMES),
  weight: v.pipe(count, v.minValue(1)),
});

const GraphPayloadSchema = v.object({
  schemaVersion: v.literal(SCHEMA_VERSION),
  // Additive to v1 (contract part 2): the exporter always writes it, but files exported before
  // it existed still load (tolerant reader). parseGraphPayload fills it in; required from v2.
  graphVersion: v.optional(v.pipe(v.string(), v.minLength(1))),
  generatedAt: v.string(),
  // Present when this build's edge plays are published (the songs feature needs it).
  playsHash: v.optional(v.string()),
  // Present when this build's artist sets file is published next to it (contract part 5, "Artist sets").
  setsHash: v.optional(v.string()),
  source: v.string(),
  stats: v.object({ nodes: count, edges: count, communities: count }),
  nodes: v.array(NodeSchema),
  edges: v.array(EdgeSchema),
});

export type GraphNode = v.InferOutput<typeof NodeSchema>;
export type GraphEdge = v.InferOutput<typeof EdgeSchema>;
/**
 * The pointer `graph/v1/latest.json` (contract part 2): which graph is live. `url` is relative
 * to the pointer's own URL. Written by src/publish_graph.py.
 */
const PointerSchema = v.object({
  graphVersion: v.pipe(v.string(), v.minLength(1)),
  url: v.pipe(v.string(), v.minLength(1)),
  sha256: v.string(),
});
export type GraphPointer = v.InferOutput<typeof PointerSchema>;

/** Cheap shape check: a pointer names a `url` and carries no `nodes`. */
export function isPointerLike(json: unknown): boolean {
  return typeof json === 'object' && json !== null && 'url' in json && !('nodes' in json);
}

/** Validate a pointer. Throws GraphLoadError ('schema'). */
export function parsePointer(json: unknown): GraphPointer {
  const result = v.safeParse(PointerSchema, json);
  if (!result.success) {
    const issue = result.issues[0];
    throw new GraphLoadError(
      'schema',
      `Invalid graph pointer at ${v.getDotPath(issue) ?? 'root'}: ${issue.message}`,
    );
  }
  return result.output;
}

/**
 * A validated payload. `graphVersion` is always present after parsing. `sourceUrl` is not in
 * the file: the loader records where it read the graph, so files published next to it (the
 * artist sets) can be found.
 */
export type GraphPayload = Omit<v.InferOutput<typeof GraphPayloadSchema>, 'graphVersion'> & {
  graphVersion: string;
  sourceUrl?: string;
};

/** Validate untrusted JSON at the boundary. Throws GraphLoadError ('version' | 'schema'). */
export function parseGraphPayload(json: unknown): GraphPayload {
  // Check the version first so an old/new file gets a clear message, not a field-level error.
  const version =
    typeof json === 'object' && json !== null && 'schemaVersion' in json
      ? json.schemaVersion
      : undefined;
  if (version !== SCHEMA_VERSION) {
    throw new GraphLoadError(
      'version',
      `Expected graph schemaVersion ${SCHEMA_VERSION}, got ${String(version)}.`,
    );
  }
  const result = v.safeParse(GraphPayloadSchema, json);
  if (!result.success) {
    const issue = result.issues[0];
    throw new GraphLoadError(
      'schema',
      `Invalid graph file at ${v.getDotPath(issue) ?? 'root'}: ${issue.message}`,
    );
  }
  const { graphVersion, ...rest } = result.output;
  return { ...rest, graphVersion: graphVersion ?? rest.generatedAt };
}
