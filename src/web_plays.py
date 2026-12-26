"""The plays behind each graph edge, for ``/api/v1/edges/plays`` (contract part 5, "Edge plays").

Built by the exporter from the same ``build_play_edges`` rows that give the edge weights, so an
edge's number of plays always equals its ``weight``. The result is split into up to 256 small
JSON files ("shards") so the site's Worker (``web/worker/plays.ts``) reads and parses only a few
KB per link. An edge's shard is the first byte of SHA-256 of its key, ``type<TAB>source<TAB>
target``; the Worker computes the same thing (``docs/contract/plays.v1.sample.json`` is the
shared example).

Only the Worker reads these files: they are not served as files.
"""

import hashlib
import json
from collections.abc import Mapping

import pandas as pd

from src.network_analytics import _names_long, build_play_edges

UNKNOWN = "ID"  # tracklist convention for an unidentified track or artist


def edge_key(edge_type: str, source: str, target: str) -> str:
    return f"{edge_type}\t{source}\t{target}"


def shard_of(key: str) -> str:
    """Two hex characters: which shard file holds this edge."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:2]


def _names_by_row(df: pd.DataFrame, prefix: str) -> dict[int, list[str]]:
    """RowID -> the row's names in column order (prefix0, prefix1, ...), without repeats."""
    long = _names_long(df, prefix)  # column order within a row is preserved
    grouped = long.groupby("RowID", sort=False)["Name"]
    return {row: list(dict.fromkeys(names)) for row, names in grouped}


def _play_records(df: pd.DataFrame) -> list[dict]:
    """One record (contract "Play") per row of the cleaned table, by position."""
    djs, artists, remixers = (_names_by_row(df, p) for p in ("DJ", "Artist", "RemixOrEdit"))
    blank = [None] * len(df)
    columns = [df[c] if c in df.columns else blank for c in ("Date", "TrackName", "Number")]
    records = []
    for row, (date, track, number) in enumerate(zip(*columns, strict=True)):
        record = {
            "date": "" if pd.isna(date) else str(date)[:10],
            "dj": djs.get(row, []),
            "artist": " & ".join(artists.get(row, [])) or UNKNOWN,
            "track": UNKNOWN if pd.isna(track) else str(track),
        }
        if row in remixers:
            record["remixer"] = " & ".join(remixers[row])
        if not pd.isna(number):
            record["position"] = int(number)
        records.append(record)
    return records


def build_plays(df: pd.DataFrame) -> dict[str, bytes]:
    """Shard name -> file bytes: ``{edge key: [plays, newest first]}``. Deterministic."""
    df = df.reset_index(drop=True)
    records = _play_records(df)
    shards: dict[str, dict[str, list[dict]]] = {}
    play_edges = build_play_edges(df)[["EdgeType", "Source", "Target", "RowID"]]
    for (edge_type, source, target), group in play_edges.groupby(["EdgeType", "Source", "Target"]):
        plays = [records[row] for row in group["RowID"]]
        # Two stable sorts: by set (DJ) and running order, then newest date first.
        plays.sort(key=lambda p: (p["dj"], p.get("position", 0)))
        plays.sort(key=lambda p: p["date"], reverse=True)
        key = edge_key(edge_type, source, target)
        shards.setdefault(shard_of(key), {})[key] = plays
    return {
        name: json.dumps(edges, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
        for name, edges in sorted(shards.items())
    }


def plays_hash(shards: Mapping[str, bytes]) -> str:
    """Identifies one build of the plays. It goes into the graph payload (``playsHash``), so a
    corrected track title or date gives a new ``graphVersion`` even if the graph is unchanged."""
    digest = hashlib.sha256()
    for name in sorted(shards):
        digest.update(name.encode())
        digest.update(hashlib.sha256(shards[name]).digest())
    return digest.hexdigest()[:16]
