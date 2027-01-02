"""Gold for the chat: three tables (artists, sets, tracklists) with genres, from the genre silver.

    uv run python -m src.export_chat_tables                      # genre silver -> local mirror
    uv run python -m src.export_chat_tables --bucket <private>   # ... -> the private S3 bucket
    uv run python -m src.export_chat_tables --dry-run            # build, print sizes, write nothing

Reads the three genre tables ``src/enrichment/genre_tables.py`` writes (``artist_table``,
``sets_table_genres``, ``cleaned_br_data_genres``) and checks they were built from the same silver
track run. Each source's tags are kept apart (``1001``, ``discogs``, ``spotify``): none is
trusted alone, so the chat sees where a tag came from. Counts are ``[{"tag", "n"}]``, most
frequent first, capped at ``MAX_TAGS``.

The tables are normalised: a track carries its own tags (the 1001tracklists label, Discogs
genres and styles) and its artists' names; the artists' Spotify genres are in the artists table.

Writes, content-addressed (same silver -> same files, nothing re-uploaded)::

    gold/chat/tables.v1/artists/<version>.json.gz
    gold/chat/tables.v1/sets/<version>.json.gz
    gold/chat/tables.v1/tracklists/<version>.json.gz
    gold/chat/tables.v1/latest.json     {"silverRunId", "tables": {name: {version, key, sha256}}}
                                        written last: the switch, so the three always match

The chat Lambda reads these with the standard library (``src/chat/sets.py``). The older single
file ``gold/chat/sets.v1/`` (``src/export_chat_sets.py``) is left as it is for a Lambda that
predates these tables.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re

import numpy as np
import pandas as pd

from src import silver
from src.enrichment import genre_tables as gt
from src.export_chat_sets import UNKNOWN, _names, _numbered, _optional, _value
from src.storage import LocalStorage, S3Storage, Storage
from src.utils.data_loading import PATHS

SCHEMA_VERSION = 1
PREFIX = "gold/chat/tables.v1/"
LATEST_KEY = PREFIX + "latest.json"
TABLES = ("artists", "sets", "tracklists")
MAX_TAGS = 10  # per count list: enough to describe an artist or set, small enough for a prompt

_TRACK_RUN = re.compile(r"cleaned_boiler_room_data/run=([^/]+)/")


# --- Helpers --------------------------------------------------------------------------------


def _list(value) -> list:
    """A list column as read back from parquet (numpy array, list or missing) as a plain list."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return []
    return list(value)


def _counts(value, cap: int = MAX_TAGS) -> list[dict]:
    """``[{"tag", "n"}]`` as plain dicts (parquet gives numpy ints), capped."""
    return [{"tag": str(c["tag"]), "n": int(c["n"])} for c in _list(value)[:cap]]


def _date(value) -> str | None:
    value = _value(value)
    if value is None:
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    return None if pd.isna(parsed) else parsed.date().isoformat()


def _int(value) -> int | None:
    value = _value(value)
    return None if value is None else int(value)


# --- The three tables -----------------------------------------------------------------------


def build_artists(artists: pd.DataFrame) -> list[dict]:
    """One row per artist, remixer and DJ (the ``artist_table``), most played first."""
    rows = []
    for _, a in artists.sort_values(["play_count", "artist"], ascending=[False, True]).iterrows():
        rows.append(
            {
                "name": str(a["artist"]),
                "roles": [str(r) for r in _list(a["roles"])],
                "play_count": int(a["play_count"]),
                "track_count": int(a["track_count"]),
                "set_count": int(a["set_count"]),
                "first_set_date": _date(a["first_set_date"]),
                "last_set_date": _date(a["last_set_date"]),
                "spotify": {
                    "id": _value(a["spotify_artist_id"]),
                    "name": _value(a["spotify_name"]),
                    "match": _value(a["spotify_match_method"]),
                },
                # Spotify's genres for the artist, then counts over plays from two sides:
                # own_*: their tracks (made or remixed) as others played them;
                # played_* and sets_1001: what they played as a DJ, and their sets' own tags.
                "genres": {
                    "spotify": [str(g) for g in _list(a["genres_spotify"])],
                    "own_1001": _counts(a["track_genre_counts_1001"]),
                    "own_discogs_genres": _counts(a["track_genre_counts_discogs"]),
                    "own_discogs_styles": _counts(a["track_style_counts_discogs"]),
                    "played_1001": _counts(a["played_genre_counts_1001"]),
                    "played_discogs_genres": _counts(a["played_genre_counts_discogs"]),
                    "played_discogs_styles": _counts(a["played_style_counts_discogs"]),
                    "sets_1001": _counts(a["set_genre_counts_1001"]),
                },
            }
        )
    return rows


def build_sets(sets: pd.DataFrame) -> list[dict]:
    """One row per set (the ``sets_table_genres``), newest first."""
    dj_cols = _numbered(sets, "DJ")
    rows = []
    for _, s in sets.iterrows():
        djs = _names(s, dj_cols) or ([str(s["DJ"])] if _value(s.get("DJ")) else [])
        platforms = _optional(s, "platforms") or _optional(s, "platform")
        rows.append(
            {
                "set_id": str(s["set_id"]),
                "dj_names": djs,
                "set_date": _date(s.get("date")),
                "title": _optional(s, "title"),
                "event": _optional(s, "event"),
                "site": _optional(s, "site"),
                "platforms": sorted(str(platforms).split("|")) if platforms else [],
                "set_url": _optional(s, "set_url"),
                "youtube_url": _optional(s, "youtube_url"),
                "duration_seconds": _int(s.get("duration_seconds")),
                "track_count": _int(s.get("track_count")),
                "genres": {
                    "1001_set": gt.split_tags(s.get("genres")),  # the set page's own tags
                    "1001_tracks": _counts(s["track_genre_counts_1001"]),
                    "discogs_genres": _counts(s["track_genre_counts_discogs"]),
                    "discogs_styles": _counts(s["track_style_counts_discogs"]),
                    "spotify_artists": _counts(s["artist_genre_counts_spotify"]),
                    "spotify_djs": [str(g) for g in _list(s["dj_genres_spotify"])],
                },
            }
        )
    rows.sort(key=lambda r: (r["set_date"] or "", r["set_id"]), reverse=True)
    return rows


def build_tracklists(tracks: pd.DataFrame) -> list[dict]:
    """One row per set: its tracks in running order (the ``cleaned_br_data_genres``)."""
    df = tracks.reset_index(drop=True)
    if "set_id" not in df.columns:
        raise ValueError("the track table has no set_id: build silver from bronze first")
    artist_cols, remix_cols = _numbered(df, "Artist"), _numbered(df, "RemixOrEdit")
    rows = []
    for set_id, group in df.groupby("set_id", sort=True):
        if "Number" in group.columns:  # running order; stable, so ties keep table order
            group = group.sort_values("Number", kind="stable", na_position="last")
        out = []
        for i, (_, t) in enumerate(group.iterrows(), start=1):
            artists = _names(t, artist_cols)
            number = _value(t["Number"]) if "Number" in t.index else None
            out.append(
                {
                    "position": int(number) if number is not None else i,
                    "title": _value(t["TrackName"]) or UNKNOWN,
                    "artist": " & ".join(artists) or UNKNOWN,
                    "artist_names": artists,
                    "remixers": _names(t, remix_cols),
                    "text": _optional(t, "track_text_raw"),
                    "label": _optional(t, "label_raw"),
                    "track_url": _optional(t, "track_url"),
                    "id_status": _optional(t, "id_status"),
                    "is_played_with": bool(_optional(t, "is_played_with")),
                    "cue_seconds": _int(t.get("cue_seconds")),
                    "genres": {
                        "1001": _value(t["genre_1001"]),
                        "discogs_genres": [str(g) for g in _list(t["genres_discogs"])],
                        "discogs_styles": [str(g) for g in _list(t["styles_discogs"])],
                    },
                }
            )
        rows.append({"set_id": str(set_id), "tracks": out})
    return rows


def build_tables(
    artists: pd.DataFrame, sets: pd.DataFrame, tracks: pd.DataFrame, silver_run_id: str | None
) -> dict[str, dict]:
    """The three payloads, each ``{"schemaVersion", "table", "silverRunId", "rows"}``."""
    built = {
        "artists": build_artists(artists),
        "sets": build_sets(sets),
        "tracklists": build_tracklists(tracks),
    }
    return {
        name: {
            "schemaVersion": SCHEMA_VERSION,
            "table": name,
            "silverRunId": silver_run_id,
            "rows": rows,
        }
        for name, rows in built.items()
    }


# --- Inputs and publishing ------------------------------------------------------------------


def track_run_of(run: silver.SilverRun) -> str | None:
    """The silver track run a genre table was built from (its manifest's ``inputs``)."""
    for item in run.manifest.get("inputs", []):
        if match := _TRACK_RUN.search(str(item.get("uri", ""))):
            return match.group(1)
    return None


def latest_genre_runs(root=silver.DEFAULT_ROOT) -> tuple[dict[str, silver.SilverRun], str]:
    """The latest run of each genre table, checked to share one track run. Raises if not."""
    names = {
        "artists": gt.ARTIST_TABLE,
        "sets": gt.SETS_TABLE,
        "tracklists": gt.TRACKS_TABLE,
    }
    runs = {}
    for name, table in names.items():
        run = silver.latest_silver_run(root, table=table)
        if run is None:
            raise SystemExit(f"no {table} run: run `python -m src.enrichment.genre_tables` first")
        runs[name] = run
    sources = {name: track_run_of(run) for name, run in runs.items()}
    if len(set(sources.values())) != 1 or None in sources.values():
        raise SystemExit(f"genre tables come from different track runs: {sources}")
    return runs, next(iter(sources.values()))


def _encode(payload: dict) -> tuple[str, bytes]:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    version = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return version, gzip.compress(body.encode("utf-8"), compresslevel=9, mtime=0)


def publish(payloads: dict[str, dict], target: Storage) -> tuple[dict, bool]:
    """Write each table (if new), then ``latest.json`` last. Returns (pointer, written)."""
    tables = {}
    blobs = {}
    for name in TABLES:
        version, data = _encode(payloads[name])
        key = f"{PREFIX}{name}/{version}.json.gz"
        tables[name] = {"version": version, "key": key, "sha256": hashlib.sha256(data).hexdigest()}
        blobs[key] = data
    pointer = {"silverRunId": payloads["artists"]["silverRunId"], "tables": tables}
    current = target.get(LATEST_KEY)
    if current is not None and json.loads(current).get("tables") == tables:
        return pointer, False
    for key, data in blobs.items():
        if target.get(key) is None:
            target.put(key, data, content_type="application/gzip")
    target.put(LATEST_KEY, json.dumps(pointer).encode(), content_type="application/json")
    return pointer, True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bucket", help="write to this S3 bucket (default: the local mirror)")
    parser.add_argument("--dry-run", action="store_true", help="build and print sizes only")
    args = parser.parse_args(argv)
    runs, track_run = latest_genre_runs()
    payloads = build_tables(
        pd.read_parquet(runs["artists"].data_path),
        pd.read_parquet(runs["sets"].data_path),
        pd.read_parquet(runs["tracklists"].data_path),
        track_run,
    )
    for name in TABLES:
        size = len(_encode(payloads[name])[1])
        print(f"{name}: {len(payloads[name]['rows'])} rows, {size / 1e6:.1f} MB gzipped")
    if args.dry_run:
        return 0
    local = PATHS.processed.dir / "publish" / "private"  # as publish_graph --target local
    target = S3Storage(args.bucket) if args.bucket else LocalStorage(local)
    pointer, written = publish(payloads, target)
    state = "written" if written else "unchanged"
    print(f"chat tables ({state}) from silver track run={track_run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
