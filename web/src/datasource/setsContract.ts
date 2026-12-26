// The artist sets file (contract part 5, "Artist sets"), written by src/web_sets.py and published
// next to the graph as graph/v1/<graphVersion>.sets.json. Validated at the boundary like the graph.
import * as v from 'valibot';
import { GraphLoadError } from './errors';

export const SETS_SCHEMA_VERSION = 1;

// Only these links are ever rendered: data can't smuggle in another scheme or host.
const TRACKLIST_URL = /^https:\/\/www\.1001tracklists\.com\/tracklist\/[^\s"<>]+$/;
const YOUTUBE_URL = /^https:\/\/www\.youtube\.com\/watch\?v=[\w-]{11}$/;

const index = v.pipe(v.number(), v.integer(), v.minValue(0));

const setSchema = v.object({
  id: v.pipe(v.string(), v.minLength(1)),
  /** YYYY-MM-DD, or '' when unknown. */
  date: v.string(),
  title: v.string(),
  /** The set's tracklist on 1001tracklists. */
  url: v.pipe(v.string(), v.regex(TRACKLIST_URL)),
  event: v.optional(v.string()),
  /** Seconds. */
  duration: v.optional(v.pipe(v.number(), v.integer(), v.minValue(0))),
  youtube: v.optional(v.pipe(v.string(), v.regex(YOUTUBE_URL))),
});

const setsFileSchema = v.object({
  schemaVersion: v.literal(SETS_SCHEMA_VERSION),
  /** Newest first; the index lists below point into it. */
  sets: v.array(setSchema),
  /** Node id -> sets the artist DJ'd. */
  played: v.record(v.string(), v.array(index)),
  /** Node id -> sets where one of their tracks or remixes was played (not ones they DJ'd). */
  appearsIn: v.record(v.string(), v.array(index)),
});

export type ArtistSet = v.InferOutput<typeof setSchema>;
export type SetsFile = v.InferOutput<typeof setsFileSchema>;
export type ArtistSets = { played: ArtistSet[]; appearsIn: ArtistSet[] };

/** Validate untrusted JSON. Throws GraphLoadError ('version' | 'schema'). */
export function parseSetsFile(json: unknown): SetsFile {
  const version =
    typeof json === 'object' && json !== null && 'schemaVersion' in json
      ? json.schemaVersion
      : undefined;
  if (version !== SETS_SCHEMA_VERSION) {
    throw new GraphLoadError(
      'version',
      `Expected sets schemaVersion ${SETS_SCHEMA_VERSION}, got ${String(version)}.`,
    );
  }
  const result = v.safeParse(setsFileSchema, json);
  if (!result.success) {
    const issue = result.issues[0];
    throw new GraphLoadError(
      'schema',
      `Invalid sets file at ${v.getDotPath(issue) ?? 'root'}: ${issue.message}`,
    );
  }
  const file = result.output;
  const lists = [...Object.values(file.played), ...Object.values(file.appearsIn)];
  if (lists.some((list) => list.some((i) => i >= file.sets.length))) {
    throw new GraphLoadError('schema', 'Invalid sets file: an index points past the last set.');
  }
  return file;
}

/** One artist's sets, newest first. Unknown artists have none. */
export function setsOf(file: SetsFile, nodeId: string): ArtistSets {
  const pick = (lists: Record<string, number[]>): ArtistSet[] =>
    ((Object.hasOwn(lists, nodeId) ? lists[nodeId] : undefined) ?? [])
      .map((i) => file.sets[i])
      .filter((set) => set !== undefined); // parseSetsFile already checked the indices
  return { played: pick(file.played), appearsIn: pick(file.appearsIn) };
}
