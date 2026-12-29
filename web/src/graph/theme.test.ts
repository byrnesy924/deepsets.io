import { describe, expect, it } from 'vitest';
import { samplePayload } from '../testing/sampleGraph';
import { applyPalette, buildGraph, edgeKey } from './buildGraph';
import { freeArea } from './focus';
import { selectionReducers } from './highlight';
import { PALETTES, communityColour } from './style';

describe('applyPalette', () => {
  it('recolours nodes and edges in place for the theme', () => {
    const graph = buildGraph(samplePayload());
    applyPalette(graph, PALETTES.light);
    expect(graph.getNodeAttribute('Ben UFO', 'color')).toBe(communityColour(0, PALETTES.light));
    const inside = edgeKey({ type: 'played', source: 'Ben UFO', target: 'Joy Orbison' });
    const cross = edgeKey({ type: 'remixed', source: 'Joy Orbison', target: 'Skream' });
    expect(graph.getEdgeAttribute(inside, 'color')).toBe(PALETTES.light.edge);
    expect(graph.getEdgeAttribute(cross, 'color')).toBe(PALETTES.light.crossEdge);
  });
});

describe('selected edges are styled by type', () => {
  const graph = buildGraph(samplePayload());
  const { edgeReducer } = selectionReducers(graph, 'Ben UFO', 'none', PALETTES.light);
  const style = (type: 'played' | 'collab') => {
    const key = edgeKey({ type, source: 'Ben UFO', target: 'Joy Orbison' });
    return edgeReducer(key, graph.getEdgeAttributes(key));
  };

  it('played/remixed: arrows in the muted tone', () => {
    expect(style('played')).toMatchObject({ type: 'arrow', color: PALETTES.light.selectedEdge });
  });

  it('collab/b2b: plain lines in the brighter "worked together" tone', () => {
    expect(style('collab')).toMatchObject({
      type: 'line',
      color: PALETTES.light.workedTogetherEdge,
    });
  });
});

describe('freeArea', () => {
  const container = { left: 0, top: 50, width: 1200, height: 800 };

  it('is the whole container without a panel', () => {
    expect(freeArea(container, null)).toEqual({ left: 0, top: 0, width: 1200, height: 800 });
  });

  it('leaves out a panel on the right, with a gap', () => {
    const panel = { left: 868, top: 62, width: 320, height: 776 };
    expect(freeArea(container, panel)).toEqual({ left: 0, top: 0, width: 856, height: 800 });
  });

  it('leaves out a bottom sheet (phones)', () => {
    const phone = { left: 0, top: 50, width: 390, height: 700 };
    // The sheet starts above the middle (50dvh tall, measured from the viewport, not the container).
    const sheet = { left: 12, top: 365, width: 366, height: 422 };
    expect(freeArea(phone, sheet)).toEqual({ left: 0, top: 0, width: 390, height: 303 });
  });

  it('starts below the top controls above a bottom sheet', () => {
    const phone = { left: 0, top: 50, width: 390, height: 700 };
    const sheet = { left: 12, top: 365, width: 366, height: 422 };
    // Search and tool buttons: bottom edge at 160 in the viewport, i.e. 110 inside the container.
    const controls = { left: 12, top: 62, width: 366, height: 98 };
    expect(freeArea(phone, sheet, 12, controls)).toEqual({
      left: 0,
      top: 122,
      width: 390,
      height: 181,
    });
  });

  it('ignores the controls if they leave no room above the sheet', () => {
    const phone = { left: 0, top: 50, width: 390, height: 700 };
    const sheet = { left: 12, top: 365, width: 366, height: 422 };
    const controls = { left: 12, top: 62, width: 366, height: 400 };
    expect(freeArea(phone, sheet, 12, controls)).toEqual({
      left: 0,
      top: 0,
      width: 390,
      height: 303,
    });
  });

  it('keeps the whole height beside a right-hand panel whatever the controls', () => {
    const panel = { left: 868, top: 62, width: 320, height: 776 };
    const controls = { left: 12, top: 62, width: 288, height: 98 };
    expect(freeArea(container, panel, 12, controls)).toEqual({
      left: 0,
      top: 0,
      width: 856,
      height: 800,
    });
  });
});
