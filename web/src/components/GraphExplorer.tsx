// Lazy-loaded root of the graph view (React.lazy in App.tsx). It and everything it imports
// (Sigma, graphology, search, panels) download after the page shell has painted.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ChatContext } from '../chat/transport';
import { useChat } from '../chat/useChat';
import { CHAT_URL, PLAYS_MOCKED, PLAYS_URL } from '../config';
import type { GraphPayload } from '../datasource/contract';
import { type PlaysSource, createApiPlaysSource } from '../datasource/playsSource';
import { createSetsSource, setsUrlFor } from '../datasource/setsSource';
import { buildGraph, edgeKey } from '../graph/buildGraph';
import { type EdgeFilter, NO_FILTER, filteredNodes, isFilterActive } from '../graph/filters';
import type { IntroPhase } from '../graph/intro';
import { computeIslands } from '../graph/islands';
import { pathSteps, pathThrough, shortestPath } from '../graph/paths';
import { edgeRef } from '../graph/plays';
import { createSearchIndex } from '../graph/search';
import { PALETTES, type ThemeName, communityColour } from '../graph/style';
import { readEdgeParam, readNodeParam, withViewParams } from '../state/url';
import { isPhoneLayout, isTouchOrNarrow } from '../state/viewport';
import type { MapActions } from './chat/ChatMarkdown';
import { ChatPanel } from './chat/ChatPanel';
import { DetailsPanel } from './DetailsPanel';
import { EdgeSongsPanel } from './EdgeSongsPanel';
import { ExploreTools } from './ExploreTools';
import { FilterPanel } from './FilterPanel';
import { GraphCanvas } from './GraphCanvas';
import { IslandList, islandName } from './IslandList';
import { Legend } from './Legend';
import { PathFinder } from './PathFinder';
import { PathSongs } from './PathSongs';
import { SearchBox } from './SearchBox';

type Props = { payload: GraphPayload; theme: ThemeName; intro: IntroPhase };

// Debug mode shows the chat's tool calls (contract 6, `?debug=1`).
const DEBUG = new URLSearchParams(window.location.search).get('debug') === '1';

export default function GraphExplorer({ payload, theme, intro }: Props) {
  const palette = PALETTES[theme];
  const playsOn = PLAYS_MOCKED || payload.playsHash !== undefined;
  // Built once per payload; theme changes recolour it in place (GraphCanvas).
  const graph = useMemo(() => buildGraph(payload), [payload]);
  const index = useMemo(() => createSearchIndex(graph), [graph]);
  const islands = useMemo(() => computeIslands(graph, 3), [graph]);
  const searchRef = useRef<HTMLInputElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const controlsRef = useRef<HTMLDivElement>(null);
  const chatInputRef = useRef<HTMLTextAreaElement>(null);
  const chatButtonRef = useRef<HTMLButtonElement>(null);

  // Selection starts from ?node= if that artist exists; an unknown id is dropped below.
  const [selectedId, setSelectedId] = useState<string | null>(() => {
    const fromUrl = readNodeParam(window.location.search);
    return fromUrl !== null && graph.hasNode(fromUrl) ? fromUrl : null;
  });
  const [selectedEdge, setSelectedEdge] = useState<string | null>(() => {
    const fromUrl = readEdgeParam(window.location.search);
    return playsOn && fromUrl !== null && graph.hasEdge(fromUrl) ? fromUrl : null;
  });
  // Null while the mock chunk loads, and always when edge songs are off (config.ts).
  const [plays, setPlays] = useState<PlaysSource | null>(() =>
    PLAYS_URL !== null && playsOn ? createApiPlaysSource(PLAYS_URL, payload.graphVersion) : null,
  );
  useEffect(() => {
    if (!PLAYS_MOCKED) return;
    let live = true;
    void import('../datasource/mockPlays').then(({ createMockPlaysSource }) => {
      if (!live) return;
      setPlays(
        createMockPlaysSource({
          graphVersion: payload.graphVersion,
          weightOf: (edge) => graph.getEdgeAttribute(edgeKey(edge), 'weight'),
          failFirst: new URLSearchParams(window.location.search).get('plays') === 'fail',
        }),
      );
    });
    return () => {
      live = false;
    };
  }, [graph, payload.graphVersion]);
  // The artist sets file, fetched on the first artist opened; none for graphs without one.
  const sets = useMemo(
    () =>
      payload.setsHash !== undefined && payload.sourceUrl !== undefined
        ? createSetsSource(setsUrlFor(payload.sourceUrl))
        : null,
    [payload],
  );
  const [filter, setFilter] = useState<EdgeFilter>(NO_FILTER);
  const [island, setIsland] = useState<number | null>(null);
  const [pathTarget, setPathTarget] = useState<string | null>(null);
  // A walk given by a chat answer (path: link or focus chip); drawn as given while it is valid.
  const [givenPath, setGivenPath] = useState<string[] | null>(null);
  const [chatOpen, setChatOpen] = useState(false);

  // Something is in the right rail (on phones: the bottom sheet).
  const sheetOpen = selectedId !== null || selectedEdge !== null || chatOpen;
  const filtersOn = isFilterActive(filter);
  const shown = useMemo(() => filteredNodes(graph, filter)?.size ?? null, [graph, filter]);
  const path = useMemo(() => {
    if (selectedId === null || pathTarget === null) return null;
    if (givenPath !== null && givenPath[0] === selectedId && givenPath.at(-1) === pathTarget) {
      // Falls back to the fewest-links path if the given one isn't linked (e.g. filtered out).
      const given = pathThrough(graph, givenPath, filter);
      if (given !== null) return given;
    }
    return shortestPath(graph, selectedId, pathTarget, filter);
  }, [graph, selectedId, pathTarget, givenPath, filter]);
  const steps = useMemo(
    () => (path === null ? null : pathSteps(graph, path, filter)),
    [graph, path, filter],
  );

  // Keep the URL in sync. replaceState: shareable links without flooding Back history.
  useEffect(() => {
    const next = withViewParams(window.location.href, selectedId, selectedEdge);
    if (next !== `${window.location.pathname}${window.location.search}${window.location.hash}`) {
      window.history.replaceState(null, '', next);
    }
  }, [selectedId, selectedEdge]);

  // A new selection starts without a path (a path always starts at the selected artist).
  const select = useCallback((id: string | null) => {
    setSelectedId(id);
    setSelectedEdge(null);
    setPathTarget(null);
    setGivenPath(null);
  }, []);
  const choosePathTarget = useCallback((id: string | null) => {
    setPathTarget(id);
    setGivenPath(null);
  }, []);
  const close = useCallback(() => {
    select(null);
    // Don't strand keyboard focus on the removed panel. Not on touch or narrow screens: focusing
    // the search box there raises the keyboard and drops the artist list over the map.
    if (!isTouchOrNarrow()) searchRef.current?.focus();
  }, [select]);
  // Beside the artist panel (desktop) closing a link's songs steps back to that artist. A phone
  // shows one sheet at a time, so closing the songs goes straight back to the map.
  const closeEdge = useCallback(() => {
    if (isPhoneLayout()) close();
    else setSelectedEdge(null);
  }, [close]);
  const pickIsland = useCallback(
    (community: number | null) => {
      select(null);
      setIsland(community);
    },
    [select],
  );

  // Escape anywhere steps back: the selection first, then a picked island. (The search box
  // stops it when it has its own use.)
  useEffect(() => {
    if (selectedId === null && island === null && selectedEdge === null) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (selectedEdge !== null) closeEdge();
      else if (selectedId !== null) close();
      else setIsland(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selectedId, selectedEdge, island, close, closeEdge]);

  const colourOf = useCallback(
    (id: string) => communityColour(graph.getNodeAttribute(id, 'community'), palette),
    [graph, palette],
  );
  const labelOf = useCallback((id: string) => graph.getNodeAttribute(id, 'label'), [graph]);
  const pickedIsland = islands.find((i) => i.community === island) ?? null;

  // What chat answers can do to the map: the same actions as search, the Islands list and the
  // path finder. Stable, so streamed answers don't re-render their links needlessly.
  const map = useMemo<MapActions>(
    () => ({
      hasNode: (id) => graph.hasNode(id),
      label: (id) => graph.getNodeAttribute(id, 'label'),
      islandCount: payload.stats.communities,
      islandOf: (id) => graph.getNodeAttribute(id, 'community'),
      selectNode: (id) => select(id),
      pickIsland: (community) => pickIsland(community),
      showPath: (ids) => {
        select(ids[0] as string);
        setPathTarget(ids.at(-1) as string);
        setGivenPath(ids);
      },
    }),
    [graph, payload.stats.communities, select, pickIsland],
  );

  // A snapshot of the view when the user presses Send (contract 6.1): never read from their text.
  const getContext = useCallback(
    (): ChatContext => ({
      graphVersion: payload.graphVersion,
      selectedNode: selectedId,
      island,
      filter: filtersOn ? { types: [...filter.types], minWeight: filter.minWeight } : null,
      path:
        path !== null && selectedId !== null && pathTarget !== null
          ? { from: selectedId, to: pathTarget, nodes: path.nodes.slice(0, 50) }
          : null,
      ...(selectedEdge !== null && { selectedEdge: edgeRef(graph, selectedEdge) }),
    }),
    [
      graph,
      payload.graphVersion,
      selectedId,
      selectedEdge,
      island,
      filtersOn,
      filter,
      path,
      pathTarget,
    ],
  );
  const chat = useChat(getContext);
  const answering = chat.state.turns.some(
    (t) => t.status === 'pending' || t.status === 'streaming',
  );

  const openChat = () => {
    setChatOpen(true);
    requestAnimationFrame(() => chatInputRef.current?.focus()); // after the panel mounts
  };
  const closeChat = useCallback(() => {
    setChatOpen(false);
    chatButtonRef.current?.focus();
  }, []);

  let announcement = '';
  if (selectedEdge !== null) {
    const [a, b] = graph.extremities(selectedEdge) as [string, string];
    announcement = `Showing the songs linking ${labelOf(a)} and ${labelOf(b)}.`;
  } else if (selectedId !== null && pathTarget !== null) {
    announcement =
      steps === null
        ? `${labelOf(selectedId)} and ${labelOf(pathTarget)} are not connected.`
        : `Path from ${labelOf(selectedId)} to ${labelOf(pathTarget)}: ${steps.length} links.`;
  } else if (selectedId !== null) {
    announcement = `Selected ${labelOf(selectedId)}, ${graph.neighbors(selectedId).length} connected artists.`;
  } else if (pickedIsland !== null) {
    announcement = `Showing the island of ${islandName(pickedIsland.topArtists)}, ${pickedIsland.size} artists.`;
  }

  return (
    <div className="absolute inset-0">
      {/* First in tab order: search and explore tools, then zoom controls, legend, details. */}
      <div
        ref={controlsRef}
        className="absolute top-3 left-3 z-10 w-72 max-sm:right-3 max-sm:w-auto"
      >
        <SearchBox index={index} colourOf={colourOf} onSelect={select} inputRef={searchRef} />
        <button
          ref={chatButtonRef}
          type="button"
          aria-expanded={chatOpen}
          onClick={chatOpen ? closeChat : openChat}
          className="mt-2 flex w-full items-center gap-2 rounded-lg border border-border bg-surface/95 px-3 py-2 text-left text-sm shadow-lg backdrop-blur hover:bg-border focus-visible:outline-2 focus-visible:outline-accent aria-expanded:font-medium"
        >
          <svg
            aria-hidden
            viewBox="0 0 16 16"
            className="size-4 text-accent"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinejoin="round"
          >
            <path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z" />
          </svg>
          Ask the Selector
          {answering && <span className="ml-auto text-xs text-muted">Answering…</span>}
        </button>
        <ExploreTools
          // The phone's bottom sheet leaves little map; the tools return when it closes.
          className={sheetOpen ? 'max-sm:hidden' : ''}
          islandStatus={pickedIsland === null ? null : islandName(pickedIsland.topArtists, 1)}
          filtersOn={filtersOn}
          islands={
            <IslandList graph={graph} palette={palette} island={island} onPick={pickIsland} />
          }
          filters={<FilterPanel graph={graph} filter={filter} onChange={setFilter} shown={shown} />}
        />
      </div>
      <GraphCanvas
        graph={graph}
        palette={palette}
        selectedId={selectedId}
        onSelect={select}
        panelRef={panelRef}
        controlsRef={controlsRef}
        filter={filter}
        island={island}
        path={path}
        selectedEdge={selectedEdge}
        onSelectEdge={playsOn ? setSelectedEdge : null}
        intro={intro}
      />
      <Legend graph={graph} palette={palette} />
      {/* Right rail: details and chat side by side. The graph centres selections in the space
          the whole rail leaves free. On phones it is a bottom sheet showing one panel. */}
      {sheetOpen && (
        <div
          ref={panelRef}
          className="absolute top-3 right-3 bottom-3 flex gap-3 max-sm:top-auto max-sm:left-3 max-sm:h-[55dvh]"
        >
          {selectedEdge !== null && plays !== null && (
            <EdgeSongsPanel
              key={selectedEdge}
              source={plays}
              edge={edgeRef(graph, selectedEdge)}
              label={labelOf}
              hasNode={(id) => graph.hasNode(id)}
              className={chatOpen ? 'max-sm:hidden' : 'max-sm:w-auto max-sm:flex-1'}
              onSelect={select}
              onClose={closeEdge}
            />
          )}
          {selectedEdge === null && selectedId !== null && (
            <DetailsPanel
              key={selectedId}
              graph={graph}
              nodeId={selectedId}
              colour={colourOf(selectedId)}
              className={chatOpen ? 'max-sm:hidden' : 'max-sm:w-auto max-sm:flex-1'}
              communityCount={payload.stats.communities}
              onSelect={select}
              onClose={close}
              onOpenEdge={playsOn ? setSelectedEdge : null}
              sets={sets}
            >
              <PathFinder
                index={index}
                colourOf={colourOf}
                label={labelOf}
                from={selectedId}
                target={pathTarget}
                steps={steps}
                filtersOn={filtersOn}
                onTarget={choosePathTarget}
                onSelect={select}
              >
                {plays !== null && steps !== null && (
                  <PathSongs
                    key={steps.flatMap((s) => s.edges).join('|')}
                    graph={graph}
                    source={plays}
                    steps={steps}
                    onOpenEdge={setSelectedEdge}
                  />
                )}
              </PathFinder>
            </DetailsPanel>
          )}
          {chatOpen && (
            <ChatPanel
              chat={chat}
              map={map}
              graphVersion={payload.graphVersion}
              debug={DEBUG}
              mocked={CHAT_URL === null}
              inputRef={chatInputRef}
              onClose={closeChat}
              className="max-sm:w-auto max-sm:flex-1"
            />
          )}
        </div>
      )}
      <p aria-live="polite" className="sr-only">
        {announcement}
      </p>
    </div>
  );
}
