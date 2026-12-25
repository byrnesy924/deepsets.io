// Recorded chat streams in the exact wire format of contract 6.2. They drive the mock transport
// (dev without a back end, and the e2e tests) and are the reference examples for the back end:
// its output should pass the same validator (mockStreams.test.ts). Artist ids are ones that
// exist in both the test fixture and the real map. {{conversationId}}, {{messageId}} and
// {{graphVersion}} are filled in when played.

export type MockScenario = {
  /** Picked when the question contains one of these words (lower case). */
  keywords: string[];
  /** HTTP status; non-2xx streams are a JSON error body instead of events. */
  status?: number;
  headers?: Record<string, string>;
  body: string;
};

const meta = `event: meta
data: {"conversationId":"{{conversationId}}","messageId":"{{messageId}}","graphVersion":"{{graphVersion}}"}

`;

const artist = `${meta}event: status
data: {"label":"Looking up Ben UFO"}

event: tool
data: {"callId":"t1","name":"search_nodes","phase":"start","input":{"query":"Ben UFO"}}

event: tool
data: {"callId":"t1","name":"search_nodes","phase":"end","ok":true,"ms":42,"summary":"1 match"}

event: status
data: {"label":"Reading Ben UFO's links"}

event: tool
data: {"callId":"t2","name":"get_neighbours","phase":"start","input":{"id":"Ben UFO","limit":25}}

: ping

event: tool
data: {"callId":"t2","name":"get_neighbours","phase":"end","ok":true,"ms":63,"summary":"1 artist, 2 links"}

event: delta
data: {"text":"[Ben UFO](node:Ben%20UFO) is linked to one artist on the map: "}

event: delta
data: {"text":"[Joy Orbison](node:Joy%20Orbison).\\n\\n"}

event: delta
data: {"text":"- Ben UFO **played** Joy Orbison's tracks twice.\\n"}

event: delta
data: {"text":"- They also *collaborated* once.\\n\\n"}

event: delta
data: {"text":"Both sit in the [same island](island:0)."}

event: focus
data: {"focusId":"f1","kind":"nodes","nodeIds":["Ben UFO","Joy Orbison"],"label":"Ben UFO and Joy Orbison"}

event: suggestions
data: {"items":["How is Ben UFO connected to Björk?","Tell me about Ben UFO's island"]}

event: done
data: {"stopReason":"end","usage":{"inputTokens":1830,"outputTokens":96}}

`;

const path = `${meta}event: status
data: {"label":"Finding a path between Ben UFO and Björk"}

event: tool
data: {"callId":"t1","name":"shortest_path","phase":"start","input":{"from":"Ben UFO","to":"Björk"}}

event: tool
data: {"callId":"t1","name":"shortest_path","phase":"end","ok":true,"ms":118,"summary":"3 links"}

event: delta
data: {"text":"[Ben UFO](node:Ben%20UFO) reaches [Björk](node:Bj%C3%B6rk) in three links:\\n\\n"}

event: delta
data: {"text":"1. Ben UFO played Joy Orbison.\\n2. Joy Orbison remixed Skream.\\n"}

event: delta
data: {"text":"3. Björk played back to back with Skream.\\n\\n[Show the path](path:Ben%20UFO,Joy%20Orbison,Skream,Bj%C3%B6rk)."}

event: focus
data: {"focusId":"f1","kind":"path","nodeIds":["Ben UFO","Joy Orbison","Skream","Björk"],"label":"Ben UFO → Björk"}

event: suggestions
data: {"items":["Only through back-to-back sets?","Who else did Skream play with?"]}

event: done
data: {"stopReason":"end"}

`;

const island = `${meta}event: status
data: {"label":"Summarising the island"}

event: tool
data: {"callId":"t1","name":"community_summary","phase":"start","input":{"community":1}}

event: tool
data: {"callId":"t1","name":"community_summary","phase":"end","ok":true,"ms":51}

event: delta
data: {"text":"The [Skream island](island:1) has two artists, [Skream](node:Skream) and "}

event: delta
data: {"text":"[Björk](node:Bj%C3%B6rk), joined by a _back to back_ set."}

event: focus
data: {"focusId":"f1","kind":"island","nodeIds":["Skream","Björk"],"label":"Skream's island"}

event: done
data: {"stopReason":"end"}

`;

const failing = `${meta}event: status
data: {"label":"Looking up Skream"}

event: delta
data: {"text":"[Skream](node:Skream) is linked to "}

event: error
data: {"code":"upstream","message":"The model stopped responding."}

`;

const long = `${meta}${Array.from(
  { length: 60 },
  (_, i) => `event: delta
data: {"text":"${i === 0 ? 'Here is a long answer about [Joy Orbison](node:Joy%20Orbison). ' : `Sentence ${i + 1} of a long answer. `}"}

`,
).join('')}event: done
data: {"stopReason":"end"}

`;

const DEFAULT: MockScenario = { keywords: [], body: artist };

export const SCENARIOS: Record<string, MockScenario> = {
  path: { keywords: ['path', 'connect', 'reach'], body: path },
  island: { keywords: ['island', 'community', 'scene'], body: island },
  failing: { keywords: ['fail'], body: failing },
  busy: {
    keywords: ['busy'],
    status: 429,
    headers: { 'Retry-After': '5' },
    body: '{"error":{"code":"rate_limited","message":"Too many requests"}}',
  },
  locked: {
    keywords: ['locked', 'off topic'],
    status: 403,
    headers: { 'Retry-After': '86400' },
    body: '{"error":{"code":"locked_out","message":"Chat is locked for 24 hours."}}',
  },
  long: { keywords: ['long', 'slow'], body: long },
  artist: DEFAULT, // anything else
};

export function pickScenario(question: string): MockScenario {
  const text = question.toLowerCase();
  return Object.values(SCENARIOS).find((s) => s.keywords.some((k) => text.includes(k))) ?? DEFAULT;
}
