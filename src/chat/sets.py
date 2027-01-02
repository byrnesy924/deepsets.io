"""Artists, sets and tracklists for the chat, with genres: the gold ``src/export_chat_tables.py``
writes (three tables, one pointer written last, so the three always match)::

    gold/chat/tables.v1/latest.json     {"silverRunId", "tables": {name: {version, key, sha256}}}
    gold/chat/tables.v1/<name>/<version>.json.gz   {"schemaVersion": 1, "table", "rows": [...]}
                                        name: artists, sets, tracklists

Until those exist it falls back to the older single file (``src/export_chat_sets.py``)::

    gold/chat/sets.v1/latest.json        {"version", "key", "sha256"}
    gold/chat/sets.v1/<version>.json.gz  {"schemaVersion": 2, "silverRunId", "sets": [...]}

Genres are kept per source (``1001``, ``discogs``, ``spotify``); none is trusted alone. Names are
the silver's, the same as the graph's node ids when both come from one silver run. Read from the
private bucket on Lambda (``S3Storage``) or a local folder (``LocalStorage``, e.g.
data/processed). Standard library only: no parquet reader in the Lambda bundle. While the Lambda
stays warm the data is kept in memory; the pointer is re-read at most every ``ttl`` seconds, and
the data files only when the pointer moves.
"""

import gzip
import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date

from src.storage import Storage

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2  # sets.v1: 2: built from silver (was bronze); silverRunId; per-track genre
PREFIX = "gold/chat/sets.v1/"
LATEST_KEY = PREFIX + "latest.json"
TABLES_SCHEMA_VERSION = 1
TABLES_PREFIX = "gold/chat/tables.v1/"
TABLES_LATEST_KEY = TABLES_PREFIX + "latest.json"
TABLES = ("artists", "sets", "tracklists")
REFRESH_TTL_SECONDS = 900.0  # a new graph lands at most daily: a 15-minute check is plenty

Counts = tuple[tuple[str, int], ...]  # (tag, n), most frequent first


def _counts(items) -> Counts:
    return tuple((c["tag"], c["n"]) for c in items or ())


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


@dataclass(frozen=True, slots=True)
class Track:
    """One track in one set ("ID" = unidentified, the tracklist convention)."""

    position: int  # running order in the set
    title: str
    artist: str  # artist_names joined with " & ", or "ID"
    artist_names: tuple[str, ...]  # graph node ids
    remixers: tuple[str, ...]  # graph node ids
    genre: str | None  # 1001tracklists' label (about a third of tracks); lower case in tables.v1
    # Only once silver is built from bronze (None / False before):
    text: str | None  # "Artists - Title (Remix)" as shown on the page
    label: str | None
    track_url: str | None
    id_status: str | None  # identified, partial_id, full_id
    is_played_with: bool  # "w/": mixed over the previous track
    cue_seconds: int | None
    # tables.v1 only: the release Discogs matched (about two thirds of tracks). The artists'
    # Spotify genres are on their Artist rows.
    discogs_genres: tuple[str, ...] = ()
    discogs_styles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DjSet:
    set_id: str  # bronze "<site>:<id>", or "legacy:<date>:<DJ>" for the legacy silver
    dj_names: tuple[str, ...]  # graph node ids
    set_date: date | None
    # tables.v1: the set page's own 1001tracklists tags; sets.v1: its tracks' labels
    genres: tuple[str, ...]
    track_count: int
    # Only once silver is built from bronze (None / empty before):
    site: str | None
    platforms: tuple[str, ...]
    set_url: str | None
    # tables.v1 only:
    title: str | None = None
    event: str | None = None
    youtube_url: str | None = None
    # its tracks' tags counted per source: 1001_tracks, discogs_genres, discogs_styles,
    # spotify_artists (genres of the artists whose tracks were played)
    genre_counts: Mapping[str, Counts] = field(default_factory=dict)
    dj_genres_spotify: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Artist:
    """One artist, remixer or DJ (tables.v1 only), with its genres per source."""

    name: str  # graph node id
    roles: tuple[str, ...]  # artist, remixer, dj
    play_count: int  # times one of their tracks was played
    track_count: int  # distinct tracks of theirs played
    set_count: int  # sets they DJed
    first_set_date: date | None
    last_set_date: date | None
    spotify_id: str | None
    spotify_name: str | None
    spotify_match: str | None  # track_search, name_search, override
    spotify_genres: tuple[str, ...]
    # counted over plays, per source and side: own_1001, own_discogs_genres/styles (their
    # tracks as others played them); played_1001, played_discogs_genres/styles (what they
    # played as a DJ); sets_1001 (the tags of the sets they played)
    genre_counts: Mapping[str, Counts] = field(default_factory=dict)


@dataclass(frozen=True)
class SetLists:
    """One version of the chat gold (three tables, or the older single file), read-only."""

    version: str
    silver_run_id: str | None  # the silver run behind it (and behind the matching graph)
    sets: Mapping[str, DjSet]
    tracklists: Mapping[str, tuple[Track, ...]]  # set_id -> tracks in running order
    by_dj: Mapping[str, tuple[str, ...]]  # casefolded DJ name -> set ids, newest first
    artists: Mapping[str, Artist] = field(default_factory=dict)  # casefolded name -> artist

    def tracklist(self, set_id: str) -> tuple[Track, ...]:
        return self.tracklists.get(set_id, ())

    def sets_for_dj(self, name: str) -> list[DjSet]:
        return [self.sets[s] for s in self.by_dj.get(name.casefold(), ())]

    def artist(self, name: str) -> Artist | None:
        return self.artists.get(name.casefold())

    @staticmethod
    def _by_dj(sets: Mapping[str, DjSet]) -> dict[str, tuple[str, ...]]:
        by_dj: dict[str, list[str]] = {}
        for s in sorted(sets.values(), key=lambda s: s.set_date or date.min, reverse=True):
            for name in dict.fromkeys(n.casefold() for n in s.dj_names):
                by_dj.setdefault(name, []).append(s.set_id)
        return {k: tuple(v) for k, v in by_dj.items()}

    @classmethod
    def from_tables(cls, version: str, payloads: Mapping[str, dict]) -> "SetLists":
        """From the three tables.v1 payloads (``artists``, ``sets``, ``tracklists``)."""
        for name in TABLES:
            schema = payloads[name].get("schemaVersion")
            if schema != TABLES_SCHEMA_VERSION:
                raise ValueError(f"chat {name} schema {schema}, expected {TABLES_SCHEMA_VERSION}")
        artists: dict[str, Artist] = {}
        for a in payloads["artists"]["rows"]:
            genres = a["genres"]
            artists.setdefault(
                a["name"].casefold(),
                Artist(
                    name=a["name"],
                    roles=tuple(a["roles"]),
                    play_count=a["play_count"],
                    track_count=a["track_count"],
                    set_count=a["set_count"],
                    first_set_date=_day(a["first_set_date"]),
                    last_set_date=_day(a["last_set_date"]),
                    spotify_id=a["spotify"]["id"],
                    spotify_name=a["spotify"]["name"],
                    spotify_match=a["spotify"]["match"],
                    spotify_genres=tuple(genres["spotify"]),
                    genre_counts={k: _counts(v) for k, v in genres.items() if k != "spotify"},
                ),
            )
        sets: dict[str, DjSet] = {}
        for s in payloads["sets"]["rows"]:
            genres = s["genres"]
            sets[s["set_id"]] = DjSet(
                set_id=s["set_id"],
                dj_names=tuple(s["dj_names"]),
                set_date=_day(s["set_date"]),
                genres=tuple(genres["1001_set"]),
                track_count=s["track_count"] or 0,
                site=s["site"],
                platforms=tuple(s["platforms"]),
                set_url=s["set_url"],
                title=s["title"],
                event=s["event"],
                youtube_url=s["youtube_url"],
                genre_counts={
                    k: _counts(genres[k])
                    for k in ("1001_tracks", "discogs_genres", "discogs_styles", "spotify_artists")
                },
                dj_genres_spotify=tuple(genres["spotify_djs"]),
            )
        tracklists: dict[str, tuple[Track, ...]] = {}
        for row in payloads["tracklists"]["rows"]:
            tracklists[row["set_id"]] = tuple(
                Track(
                    position=t["position"],
                    title=t["title"],
                    artist=t["artist"],
                    artist_names=tuple(t["artist_names"]),
                    remixers=tuple(t["remixers"]),
                    genre=t["genres"]["1001"],
                    text=t["text"],
                    label=t["label"],
                    track_url=t["track_url"],
                    id_status=t["id_status"],
                    is_played_with=t["is_played_with"],
                    cue_seconds=t["cue_seconds"],
                    discogs_genres=tuple(t["genres"]["discogs_genres"]),
                    discogs_styles=tuple(t["genres"]["discogs_styles"]),
                )
                for t in row["tracks"]
            )
        return cls(
            version=version,
            silver_run_id=payloads["artists"].get("silverRunId"),
            sets=sets,
            tracklists=tracklists,
            by_dj=cls._by_dj(sets),
            artists=artists,
        )

    @classmethod
    def from_payload(cls, version: str, payload: dict) -> "SetLists":
        if payload.get("schemaVersion") != SCHEMA_VERSION:
            raise ValueError(
                f"chat sets schema {payload.get('schemaVersion')}, expected {SCHEMA_VERSION}"
            )
        sets: dict[str, DjSet] = {}
        tracklists: dict[str, tuple[Track, ...]] = {}
        for s in payload["sets"]:
            tracklists[s["set_id"]] = tuple(
                Track(
                    **{
                        **t,
                        "artist_names": tuple(t["artist_names"]),
                        "remixers": tuple(t["remixers"]),
                    }
                )
                for t in s["tracks"]
            )
            sets[s["set_id"]] = DjSet(
                set_id=s["set_id"],
                dj_names=tuple(s["dj_names"]),
                set_date=date.fromisoformat(s["set_date"]) if s["set_date"] else None,
                genres=tuple(s["genres"]),
                track_count=s["track_count"],
                site=s["site"],
                platforms=tuple(s["platforms"]),
                set_url=s["set_url"],
            )
        return cls(
            version=version,
            silver_run_id=payload.get("silverRunId"),
            sets=sets,
            tracklists=tracklists,
            by_dj=cls._by_dj(sets),
        )


class SetListsLoader:
    """Serves the current set lists; reloads when ``latest.json`` names a new version.

    Like ``GraphLoader``: if a refresh fails but data is already loaded, the old data keeps
    serving (logged) and a later request tries again.
    """

    def __init__(
        self,
        storage: Storage,
        ttl: float = REFRESH_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._storage = storage
        self._ttl = ttl
        self._clock = clock
        self._data: SetLists | None = None
        self._checked_at = 0.0

    def get(self) -> SetLists:
        """The current set lists. Blocking (storage reads); call it from a worker thread."""
        now = self._clock()
        if self._data is not None and now - self._checked_at < self._ttl:
            return self._data
        try:
            self._data = self._refresh()
        except Exception:
            if self._data is None:
                raise
            log.exception("set lists refresh failed; still serving %s", self._data.version)
        self._checked_at = now
        return self._data

    def _read(self, key: str) -> bytes:
        data = self._storage.get(key)
        if data is None:
            raise FileNotFoundError(key)
        return data

    def _verified(self, entry: dict, pointer_key: str) -> dict:
        data = self._read(entry["key"])
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError(f"{entry['key']} doesn't match the sha256 in {pointer_key}")
        return json.loads(gzip.decompress(data))

    def _tables_pointer(self) -> bytes | None:
        """The tables.v1 pointer, or None if it can't be read. The Lambda has no ListBucket, so
        S3 answers a missing key with AccessDenied rather than NoSuchKey: treat any failure as
        "not published yet" and use the older file (logged, so a real fault still shows)."""
        try:
            return self._storage.get(TABLES_LATEST_KEY)
        except Exception as e:  # noqa: BLE001 - fall back, never fail the chat over it
            log.warning("no chat tables (%s: %s); using %s", type(e).__name__, e, LATEST_KEY)
            return None

    def _refresh(self) -> SetLists:
        tables = self._tables_pointer()
        if tables is not None:
            pointer = json.loads(tables)
            version = ".".join(pointer["tables"][name]["version"] for name in TABLES)
            if self._data is not None and self._data.version == version:
                return self._data
            payloads = {
                name: self._verified(pointer["tables"][name], TABLES_LATEST_KEY) for name in TABLES
            }
            loaded = SetLists.from_tables(version, payloads)
        else:  # the older single file, until the tables are first published
            pointer = json.loads(self._read(LATEST_KEY))
            if self._data is not None and self._data.version == pointer["version"]:
                return self._data
            payload = self._verified(pointer, LATEST_KEY)
            loaded = SetLists.from_payload(pointer["version"], payload)
        log.info(
            "loaded chat data %s from silver run=%s (%d sets, %d artists)",
            loaded.version,
            loaded.silver_run_id,
            len(loaded.sets),
            len(loaded.artists),
        )
        return loaded
