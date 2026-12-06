/**
 * First-visit introduction: `waiting` (popup open, map pulled back behind it), `playing` (the
 * visitor pressed "Explore the graph": the camera swoops in), `skip` (returning visitor or
 * deep link: no intro).
 */
export type IntroPhase = 'waiting' | 'playing' | 'skip';

/** Where the camera starts: zoomed in almost to a single node (ratio far below 1) and slightly
 * turned, so the whole map rushes out onto the screen as it pulls back. */
export const INTRO_START = { ratio: 0.015, angle: 0.4 } as const;
export const INTRO_END = { ratio: 1, angle: 0 } as const;
export const INTRO_MS = 1800;
