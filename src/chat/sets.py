"""The sets and their tracklists for the chat: the gold file ``src/export_chat_sets.py`` writes.

    gold/chat/sets.v1/latest.json        {"version", "key", "sha256"}
    gold/chat/sets.v1/<version>.json.gz  {"schemaVersion": 1, "sets": [... each with "tracks"]}

Read from the private bucket on Lambda (``S3Storage``) or a local folder (``LocalStorage``,
e.g. data/processed). Standard library only: no parquet reader in the Lambda bundle. While the
Lambda stays warm the data is kept in memory; the pointer is re-read at most every ``ttl``
seconds, and the data file only when the pointer moves.
"""

import gzip
import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date

from src.storage import Storage

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
PREFIX = "gold/chat/sets.v1/"
LATEST_KEY = PREFIX + "latest.json"
REFRESH_TTL_SECONDS = 900.0  # scrapes land at most daily: a 15-minute check is plenty


@dataclass(frozen=True, slots=True)
class SetLink:
    link_type: str  # youtube, soundcloud, mixcloud, apple_music, short_link, ...
    media_id: str | None
    url: str | None


@dataclass(frozen=True, slots=True)
class Track:
    """One track in one set, as shown on the page ("ID" rows are unidentified)."""

    position: int  # 1-based running order
    text: str | None  # "Artists - Title (Remix)"
    title: str | None
    artist: str | None
    label: str | None
    artist_names: tuple[str, ...]
    artist_roles: tuple[str, ...]  # parallel to artist_names: artist, featured, remixer
    remix_type: str | None
    is_played_with: bool  # "w/": mixed over the previous track
    cue_seconds: int | None
    id_status: str  # identified, partial_id, full_id
    track_url: str | None


@dataclass(frozen=True, slots=True)
class DjSet:
    set_id: str  # "<site>:<site_set_id>", e.g. "1001tracklists:1qp11qkk"
    site: str
    platforms: tuple[str, ...]  # every platform of this site that lists it, e.g. BoilerRoom
    set_url: str
    title: str
    dj_names: tuple[str, ...]
    set_date: date | None
    event: str | None
    genres: tuple[str, ...]
    duration: str | None
    track_count: int
    ided_count: int | None
    links: tuple[SetLink, ...]


@dataclass(frozen=True)
class SetLists:
    """One version of the gold file, read-only."""

    version: str
    sets: Mapping[str, DjSet]
    tracklists: Mapping[str, tuple[Track, ...]]  # set_id -> tracks in running order
    by_dj: Mapping[str, tuple[str, ...]]  # casefolded DJ name -> set ids, newest first

    def tracklist(self, set_id: str) -> tuple[Track, ...]:
        return self.tracklists.get(set_id, ())

    def sets_for_dj(self, name: str) -> list[DjSet]:
        return [self.sets[s] for s in self.by_dj.get(name.casefold(), ())]

    @classmethod
    def from_payload(cls, version: str, payload: dict) -> "SetLists":
        if payload.get("schemaVersion") != SCHEMA_VERSION:
            raise ValueError(f"chat sets schema {payload.get('schemaVersion')}, expected 1")
        sets: dict[str, DjSet] = {}
        tracklists: dict[str, tuple[Track, ...]] = {}
        for s in payload["sets"]:
            tracklists[s["set_id"]] = tuple(
                Track(
                    **{
                        **t,
                        "artist_names": tuple(t["artist_names"]),
                        "artist_roles": tuple(t["artist_roles"]),
                    }
                )
                for t in s["tracks"]
            )
            sets[s["set_id"]] = DjSet(
                set_id=s["set_id"],
                site=s["site"],
                platforms=tuple(s["platforms"]),
                set_url=s["set_url"],
                title=s["title"],
                dj_names=tuple(s["dj_names"]),
                set_date=date.fromisoformat(s["set_date"]) if s["set_date"] else None,
                event=s["event"],
                genres=tuple(s["genres"]),
                duration=s["duration"],
                track_count=s["track_count"],
                ided_count=s["ided_count"],
                links=tuple(SetLink(**link) for link in s["links"]),
            )
        by_dj: dict[str, list[str]] = {}
        for s in sorted(sets.values(), key=lambda s: s.set_date or date.min, reverse=True):
            for name in dict.fromkeys(n.casefold() for n in s.dj_names):
                by_dj.setdefault(name, []).append(s.set_id)
        return cls(version, sets, tracklists, {k: tuple(v) for k, v in by_dj.items()})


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

    def _refresh(self) -> SetLists:
        pointer = json.loads(self._read(LATEST_KEY))
        if self._data is not None and self._data.version == pointer["version"]:
            return self._data
        data = self._read(pointer["key"])
        if hashlib.sha256(data).hexdigest() != pointer["sha256"]:
            raise ValueError(f"{pointer['key']} doesn't match the sha256 in latest.json")
        loaded = SetLists.from_payload(pointer["version"], json.loads(gzip.decompress(data)))
        log.info("loaded set lists %s (%d sets)", loaded.version, len(loaded.sets))
        return loaded
