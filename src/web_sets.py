"""The sets behind each artist, for the web map's artist panel (contract part 5, "Artist sets").

One small JSON file per graph build, published next to the graph as
``graph/v1/<graphVersion>.sets.json`` (``src/publish_graph.py``) and fetched by the browser the
first time an artist is opened::

    {
      "schemaVersion": 1,
      "sets": [{"id", "date", "title", "url", "event"?, "duration"?, "youtube"?}, ...],
      "played":    {"<node id>": [set index, ...]},   # sets the artist DJ'd (DJ0, DJ1, ...)
      "appearsIn": {"<node id>": [set index, ...]}    # sets where one of their tracks or
    }                                                 # remixes was played, minus "played"

``sets`` is sorted newest first, so every index list is too. Artist names come from the
cleaned track table (``set_id`` + ``DJ*`` / ``Artist*`` / ``RemixOrEdit*``), so they are
exactly the graph's node ids; only names that are nodes are listed. Set details come from the
silver sets table (``src/silver_sets.py``) when there is one; without it a set still has its
date, DJ and 1001tracklists link from the track table.
"""

import hashlib
import json

import pandas as pd

from src.network_analytics import _names_long

SETS_SCHEMA_VERSION = 1


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _set_records(df: pd.DataFrame, details: pd.DataFrame | None) -> list[dict]:
    """One record per set in the track table, newest first (ties: by id)."""
    base = df.drop_duplicates("set_id")
    meta = details.set_index("set_id") if details is not None else pd.DataFrame()
    records = []
    for row in base.itertuples(index=False):
        m = meta.loc[row.set_id].to_dict() if row.set_id in meta.index else {}
        dj = _text(getattr(row, "DJ", None))
        record = {
            "id": row.set_id,
            "date": "" if pd.isna(row.Date) else str(row.Date)[:10],
            "title": _text(m.get("title")) or dj or row.set_id,
            "url": _text(m.get("set_url")) or row.set_url,
        }
        optional = {
            "event": _text(m.get("event")),
            "duration": None
            if pd.isna(m.get("duration_seconds"))
            else int(m.get("duration_seconds")),
            "youtube": _text(m.get("youtube_url")),
        }
        record.update({k: v for k, v in optional.items() if v is not None})
        records.append(record)
    records.sort(key=lambda r: r["id"])
    records.sort(key=lambda r: r["date"], reverse=True)  # stable: newest first, then by id
    return records


def _sets_by_name(
    df: pd.DataFrame, prefixes: tuple[str, ...], index: dict[str, int], nodes
) -> dict:
    """Node id -> sorted set indices, from the numbered name columns ``prefix0, prefix1...``."""
    long = pd.concat([_names_long(df, p) for p in prefixes], ignore_index=True)
    if long.empty:
        return {}
    long = long[long["Name"].isin(nodes)]
    long = long.assign(Set=df["set_id"].to_numpy()[long["RowID"].to_numpy(dtype=int)])
    long["Index"] = long["Set"].map(index)
    return {name: sorted(set(group.tolist())) for name, group in long.groupby("Name")["Index"]}


def build_sets(df: pd.DataFrame, details: pd.DataFrame | None, node_ids) -> bytes | None:
    """The sets file's bytes (deterministic), or None when the track table has no ``set_id``
    (the legacy CSV input): then the map simply has no sets section."""
    if "set_id" not in df.columns:
        return None
    df = df.reset_index(drop=True)
    nodes = set(node_ids)
    records = _set_records(df, details)
    index = {r["id"]: i for i, r in enumerate(records)}
    played = _sets_by_name(df, ("DJ",), index, nodes)
    appears = _sets_by_name(df, ("Artist", "RemixOrEdit"), index, nodes)
    for name in list(appears):
        own = set(played.get(name, ()))
        appears[name] = [i for i in appears[name] if i not in own]
        if not appears[name]:
            del appears[name]
    body = {
        "schemaVersion": SETS_SCHEMA_VERSION,
        "sets": records,
        "played": played,
        "appearsIn": appears,
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )


def sets_hash(data: bytes) -> str:
    """Identifies one build of the sets file. It goes into the graph payload (``setsHash``), so
    a corrected title or a new YouTube link gives a new ``graphVersion``."""
    return hashlib.sha256(data).hexdigest()[:16]
