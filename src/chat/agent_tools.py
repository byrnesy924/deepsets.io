"""Retrieval tools for the chat: plain lookups over the in-memory graph and set lists.

No LLM calls and no network: every tool reads the `ChatGraph` (graph.py) and `SetLists` (sets.py)
the harness already passes to ``ChatCore.answer``. Each tool returns a small JSON-able dict (so the
answer agent can be given it as text, and `events.Tool.summary` can describe it) and never raises
for "not found": it returns an empty result with a ``note`` instead.

The tool names match the retrieval steps in agents.py (``RetrievalStep``). Wiring (core.py runs a
TriagePlan's steps through ``AgentTools.run``) is not done yet.

Implemented: exact_artist_retrieval, get_neighbours, get_island, get_sets, get_artist,
shortest_path, genre_search, graph_overview, run. Not yet: vector_search_artists,
vector_search_only_djs (skeletons).

Edge direction (graph contract): ``played``/``remixed`` run source -> target, where the source is
the DJ who played (or remixed) a track by the target. ``collab``/``b2b`` are undirected.
"""

from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz, process

from src.chat.agents import (
    ExactArtistRetrieval,
    GenreSearch,
    GetArtist,
    GetIsland,
    GetNeighbours,
    GetSets,
    GraphOverview,
    RetrievalStep,
    ShortestPath,
    VectorSearchArtists,
    VectorSearchOnlyDjs,
)
from src.chat.graph import ChatGraph
from src.chat.sets import SetLists

# Caps keep the answer agent's prompt (and the bill) small. Tune here.
MAX_SEARCH_RESULTS = 5
MAX_NEIGHBOURS = 25
MAX_ISLAND_MEMBERS = 25
MAX_SETS = 10
MAX_TRACKS_PER_SET = 40
MAX_GENRE_RESULTS = 10
MAX_OVERVIEW_ISLANDS = 5
MAX_OVERVIEW_MEMBERS = 5
MAX_OVERVIEW_ARTISTS = 10
MAX_ARTIST_TAGS = 5  # per genre source in an artist profile
MAX_SET_TAGS = 5  # per genre source on a set in get_sets
MAX_TOP_SETS = 5  # in genre_search
MAX_KNOWN_GENRES = 40  # suggestions when no genre matches
FUZZY_MIN_SCORE = 80  # rapidfuzz 0-100; below this a name is "no match"

UNDIRECTED_TYPES = frozenset({"collab", "b2b"})

# Where a track's genre tags come from (kept apart: none is reliable alone). 1001: the
# tracklist's label; discogs: the matched release's genres and styles; spotify: its artists'
# (and remixers') Spotify genres, from the artists table.
GENRE_SOURCES = ("1001", "discogs", "spotify")


@dataclass(frozen=True)
class _TrackTags:
    """Every track's tags per source, built once per chat data version."""

    by_track: dict[str, list[dict[str, frozenset[str]]]]  # set_id -> per track: source -> tags
    vocabulary: dict[str, dict[str, str]]  # source -> casefolded tag -> as written
    frequency: dict[str, Counter[str]]  # source -> tag as written -> tracks
    coverage: dict[str, float]  # source -> share of tracks with at least one tag


_tags_cache: dict[str, _TrackTags] = {}  # chat data version -> tags; one entry, the newest


def _track_tags_for(sets: SetLists) -> _TrackTags:
    cached = _tags_cache.get(sets.version)
    if cached is not None:
        return cached
    vocabulary: dict[str, dict[str, str]] = {src: {} for src in GENRE_SOURCES}
    frequency: dict[str, Counter[str]] = {src: Counter() for src in GENRE_SOURCES}
    tagged: Counter[str] = Counter()
    by_track: dict[str, list[dict[str, frozenset[str]]]] = {}
    total = 0
    for set_id, tracks in sets.tracklists.items():
        rows = []
        for t in tracks:
            spotify: list[str] = []
            for name in (*t.artist_names, *t.remixers):
                artist = sets.artist(name)
                if artist is not None:
                    spotify.extend(artist.spotify_genres)
            raw = {
                "1001": [t.genre] if t.genre else [],
                "discogs": [*t.discogs_genres, *t.discogs_styles],
                "spotify": spotify,
            }
            row = {}
            for src, values in raw.items():
                row[src] = frozenset(v.casefold() for v in values)
                for v in dict.fromkeys(values):
                    vocabulary[src].setdefault(v.casefold(), v)
                    frequency[src][v] += 1
                tagged[src] += bool(values)
            rows.append(row)
            total += 1
        by_track[set_id] = rows
    result = _TrackTags(
        by_track=by_track,
        vocabulary=vocabulary,
        frequency=frequency,
        coverage={src: tagged[src] / total if total else 0.0 for src in GENRE_SOURCES},
    )
    _tags_cache.clear()
    _tags_cache[sets.version] = result
    return result


def _tag_counts(counts, cap: int = MAX_ARTIST_TAGS) -> list[dict[str, Any]]:
    return [{"tag": tag, "n": n} for tag, n in counts[:cap]]


@dataclass(frozen=True)
class _Index:
    """Lookups built once per graph version (the graph is read-only, so they never go stale)."""

    exact: dict[str, str]  # casefolded id or label -> node id
    labels: dict[str, str]  # node id -> casefolded label (the fuzzy choices)
    edges_by_node: dict[str, list[dict]] = field(default_factory=dict)  # node id -> its edges


_index_cache: dict[str, _Index] = {}  # graph_version -> index; one entry, the newest


def _index_for(graph: ChatGraph) -> _Index:
    cached = _index_cache.get(graph.graph_version)
    if cached is not None:
        return cached
    exact: dict[str, str] = {}
    labels: dict[str, str] = {}
    for node_id, node in graph.nodes.items():
        label = str(node.get("label") or node_id)
        labels[node_id] = label.casefold()
        exact.setdefault(label.casefold(), node_id)
        exact.setdefault(node_id.casefold(), node_id)
    edges_by_node: dict[str, list[dict]] = {}
    for edge in graph.edges:
        edges_by_node.setdefault(edge["source"], []).append(edge)
        if edge["target"] != edge["source"]:
            edges_by_node.setdefault(edge["target"], []).append(edge)
    index = _Index(exact=exact, labels=labels, edges_by_node=edges_by_node)
    _index_cache.clear()
    _index_cache[graph.graph_version] = index
    return index


class AgentTools:
    """The tools, bound to one graph version and (optionally) the set lists for one turn.

    Build one per turn: ``AgentTools(graph, sets)``. ``sets`` is None when the sets file isn't
    configured; ``get_sets`` then says so rather than failing.
    """

    def __init__(self, graph: ChatGraph, sets: SetLists | None = None):
        self.graph = graph
        self.sets = sets
        self._index = _index_for(graph)

    # ---- dispatch ------------------------------------------------------------------------

    def run(self, step: RetrievalStep) -> dict[str, Any]:
        """Run one triage step. Steps without a tool yet (shortest_path, graph_overview) return
        a note instead of raising, so one unbuilt step never fails the whole turn."""
        handler = _DISPATCH.get(type(step))
        if handler is None:
            return {"tool": step.tool, "note": f"The {step.tool} tool isn't available yet."}
        return handler(self, step)

    # ---- the four tools --------------------------------------------------------------------

    def exact_artist_retrieval(self, query: str) -> dict[str, Any]:
        """Find artists (graph nodes) by name, tolerant of misspellings.

        Order: exact id/label match (casefolded), then ``rapidfuzz`` over labels
        (score >= FUZZY_MIN_SCORE, top MAX_SEARCH_RESULTS).
        Returns: {"query", "matches": [{"id", "label", "score", "community", "degree"}], "note"?}
        """
        matches = []
        for node_id, score in self._match(query):
            node = self.graph.nodes[node_id]
            matches.append(
                {
                    **self._node_ref(node_id),
                    "score": round(score),
                    "community": node.get("community"),
                    "degree": node.get("degree"),
                }
            )
        result: dict[str, Any] = {"query": query, "matches": matches}
        if not matches:
            result["note"] = f"No artist in the graph matches '{query}'."
        return result

    def genre_search(
        self,
        genre: str,
        year_from: int | None = None,
        year_to: int | None = None,
        source: str = "all",
    ) -> dict[str, Any]:
        """Tracks, artists, DJs, sets and islands of a genre, optionally within a span of years.

        Genre lives on the plays (a DJ playing a track in a set): the tracks in
        ``SetLists.tracklists``. A track's tags come from three sources, kept apart because none
        is reliable alone (``GENRE_SOURCES``): its 1001tracklists label, the Discogs genres and
        styles of its release, and the Spotify genres of its artists. A track counts when any
        searched source tags it with a matching genre; ``tracks_by_source`` says which.
        ``artists_tagged`` are the artists Spotify itself tags with the genre, most played first.

        ``genre`` is matched per source against the tags present: exact (casefolded), then as
        part of a tag ("garage" matches "bassline / garage / grime"), then fuzzily.
        Returns: {"genre", "source", "matched_genres": {source: [...]}, "years", "tracks",
                  "tracks_by_source", "sets", "top_artists": [{id, label, plays, island}],
                  "top_djs": [{id, label, plays, sets}], "top_sets": [{set_id, djs, date,
                  tracks}], "artists_tagged": [{id, label, plays}], "top_islands": [{"island",
                  "plays", "size"}], "coverage", "note"?}
        """
        if self.sets is None:
            return {"genre": genre, "note": "Set lists aren't available right now."}
        sources = GENRE_SOURCES if source == "all" else (source,)
        tags = _track_tags_for(self.sets)
        matched: dict[str, set[str]] = {}
        for src in sources:
            found = self._match_genres(genre, tags.vocabulary[src])
            if found:
                matched[src] = found
        if not matched:
            known = Counter(
                {g: n for src in sources for g, n in tags.frequency[src].items()}
            ).most_common(MAX_KNOWN_GENRES)
            return {
                "genre": genre,
                "source": source,
                "note": f"No genre matches '{genre}'.",
                "known_genres": [g for g, _ in known],
            }

        artist_plays: Counter[str] = Counter()
        dj_plays: Counter[str] = Counter()
        set_plays: Counter[str] = Counter()
        dj_sets: dict[str, set[str]] = {}
        by_source: Counter[str] = Counter()
        track_count = 0
        for s in self.sets.sets.values():
            if year_from or year_to:
                if s.set_date is None:
                    continue
                if (year_from and s.set_date.year < year_from) or (
                    year_to and s.set_date.year > year_to
                ):
                    continue
            for i, t in enumerate(self.sets.tracklist(s.set_id)):
                track_tags = tags.by_track[s.set_id][i]
                hits = [src for src, found in matched.items() if track_tags[src] & found]
                if not hits:
                    continue
                by_source.update(hits)
                track_count += 1
                set_plays[s.set_id] += 1
                artist_plays.update(t.artist_names)
                for dj in s.dj_names:
                    dj_plays[dj] += 1
                    dj_sets.setdefault(dj, set()).add(s.set_id)

        island_plays: Counter[int] = Counter()
        top_artists = []
        for name, plays in artist_plays.most_common():
            island = self.graph.nodes.get(name, {}).get("community")
            if isinstance(island, int):
                island_plays[island] += plays
            if len(top_artists) < MAX_GENRE_RESULTS:
                top_artists.append({**self._ref(name), "plays": plays, "island": island})
        tagged = []
        if "spotify" in matched:
            for a in sorted(self.sets.artists.values(), key=lambda a: -a.play_count):
                if matched["spotify"] & {g.casefold() for g in a.spotify_genres}:
                    tagged.append({**self._ref(a.name), "plays": a.play_count})
                    if len(tagged) == MAX_GENRE_RESULTS:
                        break
        result: dict[str, Any] = {
            "genre": genre,
            "source": source,
            "matched_genres": {
                src: sorted(tags.vocabulary[src][g] for g in found)
                for src, found in matched.items()
            },
            "years": {"from": year_from, "to": year_to},
            "tracks": track_count,
            "tracks_by_source": dict(by_source),
            "sets": len(set_plays),
            "top_artists": top_artists,
            "top_djs": [
                {**self._ref(dj), "plays": plays, "sets": len(dj_sets[dj])}
                for dj, plays in dj_plays.most_common(MAX_GENRE_RESULTS)
            ],
            "top_sets": [self._set_ref(s, n) for s, n in set_plays.most_common(MAX_TOP_SETS)],
            "artists_tagged": tagged,
            "top_islands": [
                {"island": k, "plays": plays, "size": len(self.graph.islands.get(k, ()))}
                for k, plays in island_plays.most_common(5)
            ],
            "coverage": {
                src: f"{tags.coverage[src]:.0%} of tracks have a {src} tag" for src in sources
            },  # fmt: skip
        }
        if not track_count:
            result["note"] = f"No {genre} tracks found" + (
                " in those years." if year_from or year_to else "."
            )
        return result

    def get_artist(self, artist: str) -> dict[str, Any]:
        """One artist's profile from the artists table: plays, sets, first and last set, and
        genres per source (capped at MAX_ARTIST_TAGS each). ``own_*`` counts describe their
        tracks as other DJs played them; ``played_*`` and ``sets_1001`` what they played as a DJ.

        Returns: {"artist": {id, label}, "roles", "plays", "tracks", "sets", "first_set",
                  "last_set", "genres": {"spotify": [...], "own_1001": [{tag, n}],
                  "own_discogs_genres", "own_discogs_styles", "played_1001",
                  "played_discogs_genres", "played_discogs_styles", "sets_1001"},
                  "spotify_match"} or a note.
        """
        if self.sets is None or not self.sets.artists:
            return {"artist": artist, "note": "Artist profiles aren't available right now."}
        row = self.sets.artist(artist.strip())  # exact name first, then the graph's fuzzy match
        if row is None and (node_id := self._resolve(artist)) is not None:
            row = self.sets.artist(node_id)
        if row is None:
            return {"artist": artist, "note": f"No artist profile matches '{artist}'."}
        return {
            "artist": self._ref(row.name),
            "roles": list(row.roles),
            "plays": row.play_count,
            "tracks": row.track_count,
            "sets": row.set_count,
            "first_set": row.first_set_date.isoformat() if row.first_set_date else None,
            "last_set": row.last_set_date.isoformat() if row.last_set_date else None,
            "genres": {
                "spotify": list(row.spotify_genres[:MAX_ARTIST_TAGS]),
                **{k: _tag_counts(v) for k, v in row.genre_counts.items()},
            },
            "spotify_match": row.spotify_match,  # track_search is surer than name_search
        }

    @staticmethod
    def _match_genres(query: str, vocabulary: dict[str, str]) -> set[str]:
        """Casefolded genres in ``vocabulary`` that ``query`` names: exact, else contained in a
        genre ("garage" in "bassline / garage / grime"), else the best fuzzy hit."""
        q = query.strip().casefold()
        if not q:
            return set()
        if q in vocabulary:
            return {q}
        if len(q) >= 3 and (contained := {g for g in vocabulary if q in g}):
            return contained
        best = process.extractOne(
            q, list(vocabulary), scorer=fuzz.WRatio, score_cutoff=FUZZY_MIN_SCORE
        )
        return {best[0]} if best else set()

    def vector_search_artists(self, query: str) -> dict[str, Any]:
        """Artists closest in meaning to a free-text query ("dark, heavy techno"), by embedding.

        TODO (not built): embed ``query`` and rank the artist cards (graphRAG_llm_engineering.md:
        offline embeddings in a .npy file, metadata alongside). This is the one tool that may
        need a model call (embedding the query) or a precomputed query index; decide before
        building. Return the same shape as ``exact_artist_retrieval`` (id, label, score,
        community, degree) so the answerer treats both alike.
        """
        raise NotImplementedError

    def vector_search_only_djs(self, query: str) -> dict[str, Any]:
        """``vector_search_artists`` restricted to artists who played a set.

        TODO (not built): the same search with a filter on ``SetLists.by_dj`` membership (artists
        who only had their tracks played are graph nodes but not DJs). Needs ``sets``; return a
        note when it is None, like ``get_sets``.
        """
        raise NotImplementedError

    def shortest_path(self, from_artist: str, to_artist: str) -> dict[str, Any]:
        """The shortest chain of links between two artists (fewest hops).

        Breadth-first search over ``graph.neighbours``, i.e. direction is ignored for reaching
        an artist ("A played B's track" links them either way); each hop then reports the real
        edge (type, direction, weight; the strongest if there are several) so the answerer can
        narrate "A played a track by B, who remixed C".
        Returns: {"from", "to", "hops", "path": [{id, label}], "links": [{"from", "to", "type",
                  "direction", "weight"}]} or a note if a name is unknown or they're not connected.
        """
        start, end = self._resolve(from_artist), self._resolve(to_artist)
        for name, node_id in ((from_artist, start), (to_artist, end)):
            if node_id is None:
                return {"from": from_artist, "to": to_artist, "hops": None, "path": [],
                        "links": [], "note": f"No artist matches '{name}'."}  # fmt: skip
        assert start is not None and end is not None
        previous: dict[str, str | None] = {start: None}
        queue = deque([start])
        while queue and end not in previous:
            here = queue.popleft()
            for other in sorted(self.graph.neighbours.get(here, ())):  # sorted: repeatable
                if other not in previous:
                    previous[other] = here
                    queue.append(other)
        result: dict[str, Any] = {
            "from": self._node_ref(start),
            "to": self._node_ref(end),
            "hops": None,
            "path": [],
            "links": [],
        }
        if end not in previous:
            result["note"] = "These two artists aren't connected by any chain of links."
            return result
        ids: list[str] = []
        node: str | None = end
        while node is not None:
            ids.append(node)
            node = previous[node]
        ids.reverse()
        result["hops"] = len(ids) - 1
        result["path"] = [self._node_ref(i) for i in ids]
        result["links"] = [self._link_between(a, b) for a, b in zip(ids, ids[1:], strict=False)]
        return result

    def get_neighbours(self, artist: str) -> dict[str, Any]:
        """Artists linked to one artist, with who played whose tracks (edges are DIRECTED).

        One entry per (neighbour, edge type). ``direction`` is "out" when the artist is the edge
        source (the artist played/remixed the neighbour's tracks), "in" when the neighbour is
        the source (the neighbour played the artist's tracks), "both" for collab/b2b.
        Returns: {"artist": {id, label}, "neighbours": [{"id", "label", "type", "direction",
                  "weight"}], "total", "truncated"}; capped at MAX_NEIGHBOURS, strongest first.
        """
        node_id = self._resolve(artist)
        if node_id is None:
            return {"artist": artist, "neighbours": [], "total": 0, "truncated": False,
                    "note": f"No artist in the graph matches '{artist}'."}  # fmt: skip
        links = []
        for edge in self._index.edges_by_node.get(node_id, ()):
            other = edge["target"] if edge["source"] == node_id else edge["source"]
            if edge["type"] in UNDIRECTED_TYPES:
                direction = "both"
            else:
                direction = "out" if edge["source"] == node_id else "in"
            links.append(
                {
                    **self._node_ref(other),
                    "type": edge["type"],
                    "direction": direction,
                    "weight": edge.get("weight"),
                }
            )
        links.sort(key=lambda link: link["weight"] or 0, reverse=True)
        return {
            "artist": self._node_ref(node_id),
            "neighbours": links[:MAX_NEIGHBOURS],
            "total": len(links),
            "truncated": len(links) > MAX_NEIGHBOURS,
        }

    def get_island(self, artist: str) -> dict[str, Any]:
        """The island (community) an artist belongs to, and who else is in it.

        Resolve the artist, read ``graph.nodes[id]["community"]``, then ``graph.islands[key]``.
        Members ranked by degree, capped at MAX_ISLAND_MEMBERS. Nodes with no int community
        (see ``ChatGraph.from_payload``) have no island: say so in ``note``.
        Returns: {"artist": {id, label}, "island": community key, "size", "members": [...],
                  "truncated"}
        """
        node_id = self._resolve(artist)
        if node_id is None:
            return {"artist": artist, "island": None, "size": 0, "members": [], "truncated": False,
                    "note": f"No artist in the graph matches '{artist}'."}  # fmt: skip
        key = self.graph.nodes[node_id].get("community")
        if not isinstance(key, int) or not self.graph.has_island(key):
            return {"artist": self._node_ref(node_id), "island": None, "size": 0, "members": [],
                    "truncated": False, "note": "This artist isn't in an island."}  # fmt: skip
        member_ids = sorted(
            self.graph.islands[key],
            key=lambda m: self.graph.nodes[m].get("degree") or 0,
            reverse=True,
        )
        return {
            "artist": self._node_ref(node_id),
            "island": key,
            "size": len(member_ids),
            "members": [
                {**self._node_ref(m), "degree": self.graph.nodes[m].get("degree")}
                for m in member_ids[:MAX_ISLAND_MEMBERS]
            ],
            "truncated": len(member_ids) > MAX_ISLAND_MEMBERS,
        }

    def get_sets(self, dj: str, with_tracklists: bool = False) -> dict[str, Any]:
        """A DJ's Boiler Room sets: dates, genres and, if asked, the tracklists.

        Resolve ``dj`` to a node id, then ``sets.sets_for_dj`` (newest first), capped at MAX_SETS.
        With ``with_tracklists`` add ``sets.tracklist(set_id)`` trimmed to MAX_TRACKS_PER_SET and
        to the fields the answerer needs (position, title, artist, genre, discogs styles).
        ``genres`` is the set page's own tags; ``genre_counts`` counts its tracks' tags per
        source (top MAX_SET_TAGS each) and the DJs' own Spotify genres.
        Returns: {"dj": {id, label}, "sets": [{"set_id", "date", "title", "genres",
                  "genre_counts", "track_count", "set_url", "tracks"?}], "total", "truncated"}
                  or a note if ``sets`` is None.
        """
        if self.sets is None:
            return {"dj": dj, "sets": [], "total": 0, "truncated": False,
                    "note": "Set lists aren't available right now."}  # fmt: skip
        node_id = self._resolve(dj)
        if node_id is None:
            return {"dj": dj, "sets": [], "total": 0, "truncated": False,
                    "note": f"No artist in the graph matches '{dj}'."}  # fmt: skip
        found = self.sets.sets_for_dj(node_id)  # newest first
        out = []
        for s in found[:MAX_SETS]:
            entry: dict[str, Any] = {
                "set_id": s.set_id,
                "date": s.set_date.isoformat() if s.set_date else None,
                "djs": list(s.dj_names),
                "title": s.title,
                "genres": list(s.genres),
                "track_count": s.track_count,
                "set_url": s.set_url,
            }
            if s.genre_counts or s.dj_genres_spotify:
                entry["genre_counts"] = {
                    **{k: _tag_counts(v, MAX_SET_TAGS) for k, v in s.genre_counts.items()},
                    "spotify_djs": list(s.dj_genres_spotify[:MAX_SET_TAGS]),
                }
            if with_tracklists:
                tracks = self.sets.tracklist(s.set_id)
                entry["tracks"] = [
                    {
                        "position": t.position,
                        "title": t.title,
                        "artist": t.artist,
                        "genre": t.genre,
                        "discogs_styles": list(t.discogs_styles),
                    }
                    for t in tracks[:MAX_TRACKS_PER_SET]
                ]
                entry["tracks_truncated"] = len(tracks) > MAX_TRACKS_PER_SET
            out.append(entry)
        result: dict[str, Any] = {
            "dj": self._node_ref(node_id),
            "sets": out,
            "total": len(found),
            "truncated": len(found) > MAX_SETS,
        }
        if not found:
            result["note"] = f"No Boiler Room sets found for {result['dj']['label']}."
        return result

    def graph_overview(self) -> dict[str, Any]:
        """The graph as a whole: its size, edge types, biggest islands and most connected artists.

        Returns: {"graph_version", "artists", "links", "link_types": {type: count}, "islands":
                  count, "biggest_islands": [{"island", "size", "top_members": [{id, label}]}],
                  "most_connected": [{id, label, degree, island}], "sets"?: {"count", "first",
                  "last"}}. ``degree`` is the weighted degree from the graph file.
        """
        graph = self.graph
        by_degree = sorted(
            graph.nodes, key=lambda n: graph.nodes[n].get("degree") or 0, reverse=True
        )
        biggest = sorted(graph.islands.items(), key=lambda kv: len(kv[1]), reverse=True)
        result: dict[str, Any] = {
            "graph_version": graph.graph_version,
            "artists": len(graph.nodes),
            "links": len(graph.edges),
            "link_types": dict(Counter(e["type"] for e in graph.edges).most_common()),
            "islands": len(graph.islands),
            "biggest_islands": [
                {
                    "island": key,
                    "size": len(members),
                    "top_members": [
                        self._node_ref(m)
                        for m in sorted(
                            members, key=lambda n: graph.nodes[n].get("degree") or 0, reverse=True
                        )[:MAX_OVERVIEW_MEMBERS]
                    ],
                }
                for key, members in biggest[:MAX_OVERVIEW_ISLANDS]
            ],
            "most_connected": [
                {
                    **self._node_ref(n),
                    "degree": graph.nodes[n].get("degree"),
                    "island": graph.nodes[n].get("community"),
                }
                for n in by_degree[:MAX_OVERVIEW_ARTISTS]
            ],
        }
        if self.sets is not None:
            dates = [s.set_date for s in self.sets.sets.values() if s.set_date]
            result["sets"] = {
                "count": len(self.sets.sets),
                "first": min(dates).isoformat() if dates else None,
                "last": max(dates).isoformat() if dates else None,
            }
        return result

    # ---- helpers ---------------------------------------------------------------------------

    def _resolve(self, name: str) -> str | None:
        """A user-written name -> a graph node id, or None. Same ladder as
        ``exact_artist_retrieval`` (exact, casefolded, then the best fuzzy hit); the tools above
        share it so an unresolved name behaves the same everywhere."""
        found = self._match(name, limit=1)
        return found[0][0] if found else None

    def _match(self, query: str, limit: int = MAX_SEARCH_RESULTS) -> list[tuple[str, float]]:
        """(node id, score 0-100) best first: the exact casefolded hit alone, else fuzzy hits."""
        query_cf = query.strip().casefold()
        if not query_cf:
            return []
        exact = self._index.exact.get(query_cf)
        if exact is not None:
            return [(exact, 100.0)]
        hits = process.extract(
            query_cf,
            self._index.labels,  # dict: results are (label, score, node id)
            scorer=fuzz.WRatio,
            limit=limit,
            score_cutoff=FUZZY_MIN_SCORE,
        )
        return [(node_id, score) for _label, score, node_id in hits]

    def _link_between(self, a: str, b: str) -> dict[str, Any]:
        """The strongest edge joining ``a`` and ``b``, described from ``a``'s side."""
        edges = [
            e for e in self._index.edges_by_node.get(a, ()) if {e["source"], e["target"]} == {a, b}
        ]
        edge = max(edges, key=lambda e: e.get("weight") or 0)
        if edge["type"] in UNDIRECTED_TYPES:
            direction = "both"
        else:
            direction = "out" if edge["source"] == a else "in"
        return {
            "from": self._node_ref(a)["label"],
            "to": self._node_ref(b)["label"],
            "type": edge["type"],
            "direction": direction,
            "weight": edge.get("weight"),
        }

    def _node_ref(self, node_id: str) -> dict[str, Any]:
        """{"id", "label"} for a node: the compact form every tool uses to name an artist."""
        return {"id": node_id, "label": self.graph.nodes[node_id].get("label") or node_id}

    def _ref(self, name: str) -> dict[str, Any]:
        """``_node_ref`` for a graph node, else the name as it is (an artist the graph leaves
        out, or chat data ahead of the map)."""
        return self._node_ref(name) if name in self.graph.nodes else {"id": name, "label": name}

    def _set_ref(self, set_id: str, tracks: int) -> dict[str, Any]:
        s = self.sets.sets[set_id]
        return {
            "set_id": set_id,
            "djs": list(s.dj_names),
            "date": s.set_date.isoformat() if s.set_date else None,
            "tracks": tracks,
        }


# What the dispatcher will use once ``run`` is written: step class -> (method name, args from step).
_DISPATCH: dict[type, Callable[[AgentTools, Any], dict[str, Any]]] = {
    ExactArtistRetrieval: lambda t, s: t.exact_artist_retrieval(s.query),
    VectorSearchArtists: lambda t, s: t.vector_search_artists(s.query),
    VectorSearchOnlyDjs: lambda t, s: t.vector_search_only_djs(s.query),
    GetNeighbours: lambda t, s: t.get_neighbours(s.artist),
    GetIsland: lambda t, s: t.get_island(s.artist),
    ShortestPath: lambda t, s: t.shortest_path(s.from_artist, s.to_artist),
    GenreSearch: lambda t, s: t.genre_search(s.genre, s.year_from, s.year_to, s.source),
    GraphOverview: lambda t, s: t.graph_overview(),
    GetSets: lambda t, s: t.get_sets(s.dj, s.with_tracklists),
    GetArtist: lambda t, s: t.get_artist(s.artist),
}
