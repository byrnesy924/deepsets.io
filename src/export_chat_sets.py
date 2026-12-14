"""Gold for the chat: every set and its tracklist, from bronze, as one gzipped JSON file.

    uv run python -m src.export_chat_sets                    # data/raw bronze -> data/processed
    uv run python -m src.export_chat_sets --bucket <private> # bronze and gold in the S3 bucket

Writes, content-addressed (same bronze -> same file, nothing re-uploaded)::

    gold/chat/sets.v1/<version>.json.gz
    gold/chat/sets.v1/latest.json        {"version", "key", "sha256"}: written last, the switch

The chat Lambda (``src/chat/sets.py``) reads only these, with the standard library: no parquet
reader in the Lambda bundle, and bronze's format stays a pipeline concern.

Bronze (scraper design, bronze contract): one folder per run and platform, visible once its
manifest exists::

    bronze/runs/site=<site>/platform=<platform>/run=<runId>/{sets,set_links,tracklists}.parquet

This reads the bronze *current view* as ``src/scrapers/bronze_store.py`` and
``load_bronze_sources`` do (kept in step by hand):
- per site and platform, each set's rows come from the run with the newest ``fetched_at``
  (ties: newest ``parser_version``, then ``run_id``);
- a set listed under several platforms of one site is kept once, from the alphabetically first
  platform, with every platform in ``platforms``. The same set on two *sites* stays two sets
  (matching across sites is silver's job).
"""

import argparse
import gzip
import hashlib
import io
import json
from dataclasses import dataclass
from datetime import date

import pyarrow.parquet as pq

from src.chat.sets import LATEST_KEY, PREFIX, SCHEMA_VERSION
from src.storage import LocalStorage, S3Storage, Storage
from src.utils.data_loading import PATHS

RUNS_PREFIX = "bronze/runs/"
MANIFEST = "_manifest.json"

# Only the columns the chat needs (bronze has more: lineage, raw HTML keys, warnings...).
SET_COLUMNS = [
    "set_id", "site", "platform", "set_url", "set_title_raw", "dj_names", "set_date",
    "event_raw", "genres_raw", "duration_raw", "track_count", "ided_count", "fetched_at",
    "parser_version",
]  # fmt: skip
TRACK_COLUMNS = [
    "set_id", "track_position", "is_played_with", "cue_seconds", "track_text_raw", "name_raw",
    "artist_raw", "label_raw", "artist_names", "artist_roles", "remix_type_raw", "id_status",
    "track_url",
]  # fmt: skip
LINK_COLUMNS = ["set_id", "link_type", "media_id", "url"]


@dataclass(frozen=True)
class _Run:
    site: str
    platform: str
    prefix: str  # ".../run=<runId>/"
    run_id: str


def committed_runs(storage: Storage) -> list[_Run]:
    """Runs with a manifest. Runs without one were aborted and are ignored."""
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


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None


def build_payload(storage: Storage) -> dict:
    """The bronze current view of every site and platform, as the chat's gold payload."""
    runs = committed_runs(storage)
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
    tracks: dict[str, list[dict]] = {}
    links: dict[str, list[dict]] = {}
    for run in runs:
        if not (ids := wanted.get(run.prefix)):
            continue
        for r in _read_rows(storage, run, "tracklists", TRACK_COLUMNS):
            if r["set_id"] in ids:
                tracks.setdefault(r["set_id"], []).append(_track(r))
        for r in _read_rows(storage, run, "set_links", LINK_COLUMNS):
            if r["set_id"] in ids:
                links.setdefault(r["set_id"], []).append(
                    {"link_type": r["link_type"], "media_id": r["media_id"], "url": r["url"]}
                )

    sets = []
    for set_id, (r, _) in sorted(chosen.items()):
        sets.append(
            {
                "set_id": set_id,
                "site": r["site"],
                "platforms": sorted(platforms[set_id]),
                "set_url": r["set_url"],
                "title": r["set_title_raw"] or "",
                "dj_names": list(r["dj_names"] or []),
                "set_date": _iso(r["set_date"]),
                "event": r["event_raw"],
                "genres": list(r["genres_raw"] or []),
                "duration": r["duration_raw"],
                "track_count": r["track_count"] or 0,
                "ided_count": r["ided_count"],
                "links": links.get(set_id, []),
                "tracks": sorted(tracks.get(set_id, []), key=lambda t: t["position"]),
            }
        )
    return {"schemaVersion": SCHEMA_VERSION, "sets": sets}


def _track(r: dict) -> dict:
    return {
        "position": r["track_position"],
        "text": r["track_text_raw"],
        "title": r["name_raw"],
        "artist": r["artist_raw"],
        "label": r["label_raw"],
        "artist_names": list(r["artist_names"] or []),
        "artist_roles": list(r["artist_roles"] or []),
        "remix_type": r["remix_type_raw"],
        "is_played_with": bool(r["is_played_with"]),
        "cue_seconds": r["cue_seconds"],
        "id_status": r["id_status"] or "identified",
        "track_url": r["track_url"],
    }


def publish(payload: dict, target: Storage) -> tuple[str, bool]:
    """Write the payload (if new) and point ``latest.json`` at it. Returns (version, written)."""
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    version = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    data = gzip.compress(body.encode("utf-8"), compresslevel=9, mtime=0)  # reproducible bytes
    key = f"{PREFIX}{version}.json.gz"
    pointer = {"version": version, "key": key, "sha256": hashlib.sha256(data).hexdigest()}
    current = target.get(LATEST_KEY)
    if current is not None and json.loads(current).get("version") == version:
        return version, False
    if target.get(key) is None:
        target.put(key, data, content_type="application/gzip")
    target.put(LATEST_KEY, json.dumps(pointer).encode(), content_type="application/json")
    return version, True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bucket", help="read bronze from and write gold to this S3 bucket")
    args = parser.parse_args(argv)
    if args.bucket:
        source = target = S3Storage(args.bucket)
    else:  # data/raw is read-only: gold goes to data/processed
        source, target = LocalStorage(PATHS.raw.dir), LocalStorage(PATHS.processed.dir)
    payload = build_payload(source)
    tracks = sum(len(s["tracks"]) for s in payload["sets"])
    version, written = publish(payload, target)
    state = "written" if written else "unchanged"
    print(f"chat sets {version} ({state}): {len(payload['sets'])} sets, {tracks} tracks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
