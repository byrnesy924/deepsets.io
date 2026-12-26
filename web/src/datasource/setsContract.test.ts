import { describe, expect, it } from 'vitest';
// Written by tests/test_web_sets.py from src/web_sets.py: the two sides read the same file.
import exporterSample from '../../../docs/contract/sets.v1.sample.json';
import { GraphLoadError } from './errors';
import { parseSetsFile, setsOf, type SetsFile } from './setsContract';

const sample = (): SetsFile => structuredClone(exporterSample) as SetsFile;

function expectError(json: unknown, kind: string) {
  try {
    parseSetsFile(json);
  } catch (err) {
    expect(err).toBeInstanceOf(GraphLoadError);
    expect((err as GraphLoadError).kind).toBe(kind);
    return;
  }
  throw new Error('expected parseSetsFile to throw');
}

describe('sets file (contract part 5, "Artist sets")', () => {
  it("accepts the exporter's sample", () => {
    expect(parseSetsFile(sample()).sets.length).toBeGreaterThan(0);
  });

  it("gives an artist's played and appears-in sets, newest first", () => {
    const file = parseSetsFile(sample());
    const ids = (nodeId: string) => {
      const { played, appearsIn } = setsOf(file, nodeId);
      return { played: played.map((s) => s.id), appearsIn: appearsIn.map((s) => s.id) };
    };
    expect(ids('Ben UFO')).toEqual({ played: ['s1'], appearsIn: ['s2'] });
    expect(ids('Joy Orbison')).toEqual({ played: ['s3'], appearsIn: ['s2', 's1'] });
    expect(ids('nobody')).toEqual({ played: [], appearsIn: [] });
    expect(ids('constructor')).toEqual({ played: [], appearsIn: [] }); // not Object.prototype
  });

  it('rejects another schema version', () => {
    expectError({ ...sample(), schemaVersion: 2 }, 'version');
  });

  it.each([
    ['a script link', { url: 'javascript:alert(1)' }],
    ['another host', { url: 'https://evil.example/tracklist/x' }],
    ['a non-YouTube recording', { youtube: 'https://www.youtube.com.evil.example/watch?v=x' }],
  ])('rejects %s', (_, change) => {
    const file = sample();
    Object.assign(file.sets[0]!, change);
    expectError(file, 'schema');
  });

  it('rejects an index past the last set', () => {
    const file = sample();
    file.played['Ben UFO'] = [file.sets.length];
    expectError(file, 'schema');
  });
});
