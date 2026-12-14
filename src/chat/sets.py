"""The sets and their tracklists for the chat, read from bronze (scraper design, bronze contract).

The scrapers write one folder per run and platform, made visible by its manifest::

    bronze/runs/site=<site>/platform=<platform>/run=<runId>/{sets,set_links,tracklists}.parquet
    bronze/runs/site=<site>/platform=<platform>/run=<runId>/_manifest.json   commit marker

This reads the bronze *current view* the same way ``src/scrapers/bronze_store.py`` and
``load_bronze_sources`` do (kept in step by hand; this side has no pandas):
- per site and platform, each set's rows come from the run with the newest ``fetched_at``
  (ties: newest ``parser_version``, then ``run_id``);
- a set listed under several platforms of one site is kept once, from the alphabetically first
  platform, with every platform in ``platforms``. The same set on two *sites* is two sets here
  (matching across sites is silver's job).

Read-only, from the private bucket on Lambda (``S3Storage``) or a local folder (``LocalStorage``,
e.g. ``data/raw``). While the Lambda stays warm it is kept in memory; the run list is re-read at
most every ``ttl`` seconds and the parquet only when a new run is committed.
"""

import hashlib
import io
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date

import pyarrow.parquet as pq

from src.storage import Storage

log = logging.getLogger(__name__)

RUNS_PREFIX = "bronze/runs/"
MANIFEST = "_manifest.json"
REFRESH_TTL_SECONDS = 900.0  # scrapes land at most daily: a 15-minute check is plenty

# Only the columns the chat needs (bronze has more: lineage, raw HTML keys, warnings...).
SET_COLUMNS = [
    "set_id", "site", "platform", "site_set_id", "set_url", "set_title_raw", "dj_names",
    "set_date", "event_raw", "genres_raw", "duration_raw", "track_count", "ided_count",
    "fetched_at", "parser_version",
]  # fmt: skip
TRACK_COLUMNS = [
    "set_id", "track_position", "is_played_with", "cue_seconds", "track_text_raw", "name_raw",
    "artist_raw", "label_raw", "artist_names", "artist_roles", "remix_type_raw", "id_status",
    "track_url",
]  # fmt: skip
LINK_COLUMNS = ["set_id", "link_type", "media_id", "url"]


@dataclass(frozen=True)
class SetLink:
    link_type: str  # youtube, soundcloud, mixcloud, apple_music, short_link, ...
    media_id: str | None
    url: str | None


@dataclass(frozen=True)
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


@dataclass(frozen=True)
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
    """One bronze snapshot, read-only."""

    version: str  # changes whenever a run is committed
    sets: Mapping[str, DjSet]
    tracklists: Mapping[str, tuple[Track, ...]]  # set_id -> tracks in running order
    by_dj: Mapping[str, tuple[str, ...]]  # casefolded DJ name -> set ids, newest first

    def tracklist(self, set_id: str) -> tuple[Track, ...]:
        return self.tracklists.get(set_id, ())

    def sets_for_dj(self, name: str) -> list[DjSet]:
        return [self.sets[s] for s in self.by_dj.get(name.casefold(), ())]


@dataclass(frozen=True)
class _Run:
    site: str
    platform: str
    prefix: str  # ".../run=<runId>/"
    run_id: str


def _committed_runs(storage: Storage) -> list[_Run]:
    """Runs with a manifest, in key order. Runs without one were aborted and are ignored."""
    runs = []
    for key in storage.list(RUNS_PREFIX):
        if not key.endswith("/" + MANIFEST):
            continue
        parts = dict(p.split("=", 1) for p in key.split("/") if "=" in p)
        if {"site", "platform", "run"} <= parts.keys():
            prefix = key.removesuffix(MANIFEST)
            runs.append(_Run(parts["site"], parts["platform"], prefix, parts["run"]))
    return runs


def _read_rows(storage: Storage, run: _Run, table: str, columns: list[str]) -> list[dict]:
    """One table of one run as dicts; columns an older run lacks come back as None."""
    data = storage.get(f"{run.prefix}{table}.parquet")
    if data is None:
        return []
    file = pq.ParquetFile(io.BytesIO(data))
    present = [c for c in columns if c in file.schema_arrow.names]
    return [{c: row.get(c) for c in columns} for row in file.read(columns=present).to_pylist()]


def _newest_key(row: dict, run: _Run) -> tuple:
    return (row["fetched_at"], row["parser_version"] or "", run.run_id)


def load_set_lists(storage: Storage) -> SetLists:
    """The bronze current view of every site and platform in ``storage``."""
    runs = _committed_runs(storage)
    if not runs:
        raise FileNotFoundError(f"no committed bronze runs under {RUNS_PREFIX}")

    # 1. Per (site, platform, set): the newest copy of its ``sets`` row, and the run holding it.
    newest: dict[tuple[str, str, str], tuple[dict, _Run]] = {}
    for run in runs:
        for row in _read_rows(storage, run, "sets", SET_COLUMNS):
            key = (run.site, run.platform, row["set_id"])
            if key not in newest or _newest_key(row, run) > _newest_key(*newest[key]):
                newest[key] = (row, run)

    # 2. One copy per set_id: the alphabetically first platform's, listing all its platforms.
    platforms: dict[str, set[str]] = {}
    chosen: dict[str, tuple[dict, _Run]] = {}
    for (_, platform, set_id), (row, run) in sorted(newest.items()):
        platforms.setdefault(set_id, set()).add(platform)
        chosen.setdefault(set_id, (row, run))

    # 3. Tracks and links, only from runs that supply a chosen set (and only those sets' rows).
    wanted: dict[str, set[str]] = {}
    for set_id, (_, run) in chosen.items():
        wanted.setdefault(run.prefix, set()).add(set_id)
    tracks: dict[str, list[Track]] = {}
    links: dict[str, list[SetLink]] = {}
    for run in runs:
        ids = wanted.get(run.prefix)
        if not ids:
            continue
        for r in _read_rows(storage, run, "tracklists", TRACK_COLUMNS):
            if r["set_id"] in ids:
                tracks.setdefault(r["set_id"], []).append(_track(r))
        for r in _read_rows(storage, run, "set_links", LINK_COLUMNS):
            if r["set_id"] in ids:
                links.setdefault(r["set_id"], []).append(
                    SetLink(r["link_type"], r["media_id"], r["url"])
                )

    sets = {
        set_id: _dj_set(row, sorted(platforms[set_id]), links.get(set_id, []))
        for set_id, (row, _) in sorted(chosen.items())
    }
    by_dj: dict[str, list[str]] = {}
    for s in sorted(sets.values(), key=lambda s: s.set_date or date.min, reverse=True):
        for name in dict.fromkeys(n.casefold() for n in s.dj_names):
            by_dj.setdefault(name, []).append(s.set_id)
    return SetLists(
        version=_version(runs),
        sets=sets,
        tracklists={k: tuple(sorted(v, key=lambda t: t.position)) for k, v in tracks.items()},
        by_dj={k: tuple(v) for k, v in by_dj.items()},
    )


def _version(runs: list[_Run]) -> str:
    digest = hashlib.sha256("\n".join(sorted(r.prefix for r in runs)).encode())
    return digest.hexdigest()[:16]


def _track(r: dict) -> Track:
    return Track(
        position=r["track_position"],
        text=r["track_text_raw"],
        title=r["name_raw"],
        artist=r["artist_raw"],
        label=r["label_raw"],
        artist_names=tuple(r["artist_names"] or ()),
        artist_roles=tuple(r["artist_roles"] or ()),
        remix_type=r["remix_type_raw"],
        is_played_with=bool(r["is_played_with"]),
        cue_seconds=r["cue_seconds"],
        id_status=r["id_status"] or "identified",
        track_url=r["track_url"],
    )


def _dj_set(r: dict, platforms: list[str], links: list[SetLink]) -> DjSet:
    return DjSet(
        set_id=r["set_id"],
        site=r["site"],
        platforms=tuple(platforms),
        set_url=r["set_url"],
        title=r["set_title_raw"] or "",
        dj_names=tuple(r["dj_names"] or ()),
        set_date=r["set_date"],
        event=r["event_raw"],
        genres=tuple(r["genres_raw"] or ()),
        duration=r["duration_raw"],
        track_count=r["track_count"] or 0,
        ided_count=r["ided_count"],
        links=tuple(links),
    )


class SetListsLoader:
    """Serves the current set lists; re-reads bronze when a new run has been committed.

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
            if self._data is None or _version(_committed_runs(self._storage)) != self._data.version:
                self._data = load_set_lists(self._storage)
                log.info("loaded set lists %s (%d sets)", self._data.version, len(self._data.sets))
        except Exception:
            if self._data is None:
                raise
            log.exception("set lists refresh failed; still serving %s", self._data.version)
        self._checked_at = now
        return self._data
