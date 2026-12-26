"""Gold for the chat: every set and its tracklist, as one gzipped JSON file.

    uv run python -m src.export_chat_sets                      # latest silver -> local mirror
    uv run python -m src.export_chat_sets --bucket <private>   # ... -> the private S3 bucket

The local mirror of the private bucket is ``data/processed/publish/private/`` (as
``publish_graph --target local``); ``src/chat_local.py`` serves the chat from it.
    uv run python -m src.export_chat_sets --silver-run <runId> # the run behind a given graph

Built from the same silver run as the web graph (``src/export_web_graph.py``), row for row as
``src/web_plays.py`` reads it, so the chat's sets are exactly the sets behind the map. Writes,
content-addressed (same silver -> same file, nothing re-uploaded)::

    gold/chat/sets.v1/<version>.json.gz
    gold/chat/sets.v1/latest.json        {"version", "key", "sha256"}: written last, the switch

The chat Lambda (``src/chat/sets.py``) reads only these, with the standard library.

Sets: one per ``set_id`` when silver has it (silver built from bronze); otherwise, for the legacy
silver, one per (``DJ``, ``Date``) with a made-up ``legacy:<date>:<DJ>`` id. Columns only bronze
gives (set URL, platforms, labels, track URLs...) are carried when present and None otherwise.
"""

import argparse
import gzip
import hashlib
import json
import re

import pandas as pd

from src.chat.sets import LATEST_KEY, PREFIX, SCHEMA_VERSION
from src.silver import get_silver_run, latest_silver_run
from src.storage import LocalStorage, S3Storage, Storage
from src.utils.data_loading import PATHS

UNKNOWN = "ID"  # tracklist convention for an unidentified track or artist (as web_plays)


def _value(v):
    """A JSON-ready scalar: None for NaN/NaT, plain int/float/str for numpy values."""
    if v is None or (not isinstance(v, (list, tuple)) and pd.isna(v)):
        return None
    return v.item() if hasattr(v, "item") else v


def _names(row: pd.Series, columns: list[str]) -> list[str]:
    """The row's names in column order (prefix0, prefix1, ...), without repeats."""
    return list(dict.fromkeys(str(row[c]) for c in columns if _value(row[c]) is not None))


def _numbered(df: pd.DataFrame, prefix: str) -> list[str]:
    cols = [c for c in df.columns if re.fullmatch(rf"{prefix}\d+", c)]
    return sorted(cols, key=lambda c: int(c[len(prefix) :]))


def _optional(row: pd.Series, column: str):
    return _value(row[column]) if column in row.index else None


def build_payload(df: pd.DataFrame, silver_run_id: str | None) -> dict:
    """The chat's gold payload from a cleaned (silver) track table."""
    df = df.reset_index(drop=True).copy()
    df["_date"] = pd.to_datetime(df["Date"], errors="coerce").dt.date
    if "set_id" in df.columns:
        df["_set"] = df["set_id"]
    else:
        df["_set"] = "legacy:" + df["_date"].astype(str) + ":" + df["DJ"].astype(str)
    dj_cols, artist_cols, remix_cols = (_numbered(df, p) for p in ("DJ", "Artist", "RemixOrEdit"))

    sets = []
    for set_id, rows in df.groupby("_set", sort=True):
        if "Number" in rows.columns:  # running order; stable, so ties keep table order
            rows = rows.sort_values("Number", kind="stable", na_position="last")
        first = rows.iloc[0]
        tracks, djs, genres = [], {}, {}
        for i, (_, row) in enumerate(rows.iterrows(), start=1):
            djs.update(dict.fromkeys(_names(row, dj_cols)))
            # TODO: enriched sets should carry genre information (DiscogsGenres / ArtistGenre,
            # graph_schema.md) so more tracks have a genre; today only the scraped label.
            genre = _value(row["Genre"]) if "Genre" in row.index else None
            if genre is not None:
                genres[str(genre)] = None
            artists = _names(row, artist_cols)
            number = _value(row["Number"]) if "Number" in row.index else None
            tracks.append(
                {
                    "position": int(number) if number is not None else i,
                    "title": _value(row["TrackName"]) or UNKNOWN,
                    "artist": " & ".join(artists) or UNKNOWN,
                    "artist_names": artists,
                    "remixers": _names(row, remix_cols),
                    "genre": genre,
                    # Bronze-only columns: present once silver is built from bronze.
                    "text": _optional(row, "track_text_raw"),
                    "label": _optional(row, "label_raw"),
                    "track_url": _optional(row, "track_url"),
                    "id_status": _optional(row, "id_status"),
                    "is_played_with": bool(_optional(row, "is_played_with")),
                    "cue_seconds": _optional(row, "cue_seconds"),
                }
            )
        platforms = _optional(first, "platforms") or _optional(first, "platform")
        sets.append(
            {
                "set_id": str(set_id),
                "dj_names": list(djs) or [str(first["DJ"])],
                "set_date": first["_date"].isoformat() if _value(first["_date"]) else None,
                "genres": list(genres),
                "track_count": len(tracks),
                "site": _optional(first, "site"),
                "platforms": sorted(str(platforms).split("|")) if platforms else [],
                "set_url": _optional(first, "set_url"),
                "tracks": tracks,
            }
        )
    return {"schemaVersion": SCHEMA_VERSION, "silverRunId": silver_run_id, "sets": sets}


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
    parser.add_argument("--silver-run", help="silver run to read (default: the latest)")
    parser.add_argument("--bucket", help="write to this S3 bucket (default: the local mirror)")
    args = parser.parse_args(argv)
    run = get_silver_run(args.silver_run) if args.silver_run else latest_silver_run()
    if run is None:
        parser.error("no silver runs yet: run `uv run python -m src.main` first")
    payload = build_payload(pd.read_parquet(run.data_path), run.run_id)
    local = PATHS.processed.dir / "publish" / "private"  # as publish_graph --target local
    target = S3Storage(args.bucket) if args.bucket else LocalStorage(local)
    tracks = sum(len(s["tracks"]) for s in payload["sets"])
    version, written = publish(payload, target)
    state = "written" if written else "unchanged"
    print(
        f"chat sets {version} ({state}) from silver run={run.run_id}: "
        f"{len(payload['sets'])} sets, {tracks} tracks"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
