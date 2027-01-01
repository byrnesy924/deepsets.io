"""Bronze for API sources: every response kept, and the answers built from them, in parts.

    bronze/api/source=<source>/run=<runId>/part-0001-responses.jsonl.gz  every request
    bronze/api/source=<source>/run=<runId>/part-0001-<kind>.parquet      the answers
    bronze/api/source=<source>/run=<runId>/manifest.json                 written last

A part is written as soon as it is done, so an interrupted run keeps what it did. The current
view (``read_parts``) is the newest answer per key across every run and part.
"""

from __future__ import annotations

import gzip
import io
import json
from dataclasses import asdict, fields

import pandas as pd

from src.storage import Storage


def write_part(
    storage: Storage, prefix: str, run_id: str, part: int, responses: list, rows, kind: str
) -> None:
    """Write one part (responses first, answers last) and empty ``responses``."""
    base = f"{prefix}/run={run_id}/part-{part:04d}"
    lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in responses)
    storage.put(
        f"{base}-responses.jsonl.gz",
        gzip.compress(lines.encode("utf-8")),
        content_type="application/gzip",
    )
    buf = io.BytesIO()
    pd.DataFrame([asdict(r) for r in rows]).to_parquet(buf, index=False)
    storage.put(f"{base}-{kind}.parquet", buf.getvalue(), content_type="application/parquet")
    responses.clear()


def read_parts(storage: Storage, prefix: str, kind: str, row_type, *, key: str) -> pd.DataFrame:
    """The newest answer per ``key`` over every ``<kind>`` part (an empty frame with
    ``row_type``'s columns if there are none). ``fetched_at`` is parsed to UTC."""
    suffix = f"-{kind}.parquet"
    keys = [k for k in storage.list(f"{prefix}/") if k.endswith(suffix)]
    frames = [pd.read_parquet(io.BytesIO(storage.get(k) or b"")) for k in keys]
    if not frames:
        return pd.DataFrame(columns=[f.name for f in fields(row_type)])
    df = pd.concat(frames, ignore_index=True)
    df["fetched_at"] = pd.to_datetime(df["fetched_at"], utc=True, format="ISO8601")
    return df.sort_values("fetched_at").drop_duplicates(key, keep="last").reset_index(drop=True)


def write_manifest(storage: Storage, prefix: str, run_id: str, manifest: dict) -> None:
    storage.put(
        f"{prefix}/run={run_id}/manifest.json",
        json.dumps(manifest, indent=2).encode("utf-8"),
        content_type="application/json",
    )
