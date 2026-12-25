"""Reads and writes the bronze layout (docs/web_scraper_design.md, bronze contract part 2).

Built on the ``Storage`` port (``src/storage.py``): ``LocalStorage(data/raw)`` locally,
``S3Storage(bucket)`` on AWS, same keys::

    bronze/html/site=<site>/set_id=<id>/fetched=<ts>.html.gz            immutable raw page
    bronze/runs/site=<site>/platform=<platform>/run=<runId>/<table>.parquet
    bronze/runs/site=<site>/platform=<platform>/run=<runId>/_manifest.json   commit marker

A run is visible to readers only once its ``_manifest.json`` exists; the manifest is written
last, after every file it lists has been read back and checked.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import types
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from typing import Literal, Union, get_args, get_origin, get_type_hints

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from src.scrapers.models import (
    FetchLogRow,
    SetIndexRow,
    SetLinkRow,
    SetRow,
    TrackRow,
    is_safe_site_set_id,
)
from src.storage import Storage

PREFIX = "bronze"
MANIFEST = "_manifest.json"
QUALITY = "quality.json"

# Table name -> row type. The parquet schema is derived from the dataclass, so it is explicit
# and stable (no type guessing from the first rows, no null-typed empty columns).
TABLES: dict[str, type] = {
    "set_index": SetIndexRow,
    "fetch_log": FetchLogRow,
    "sets": SetRow,
    "set_links": SetLinkRow,
    "tracklists": TrackRow,
}

_SCALARS = {
    str: pa.string(),
    int: pa.int64(),
    bool: pa.bool_(),
    date: pa.date32(),
    datetime: pa.timestamp("us", tz="UTC"),
}


def _arrow_type(tp) -> pa.DataType:
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        (inner,) = [a for a in get_args(tp) if a is not type(None)]
        return _arrow_type(inner)
    if origin is Literal:
        return pa.string()
    if origin is list:
        return pa.list_(_arrow_type(get_args(tp)[0]))
    return _SCALARS[tp]


def arrow_schema(row_type: type) -> pa.Schema:
    hints = get_type_hints(row_type)
    return pa.schema([pa.field(name, _arrow_type(tp)) for name, tp in hints.items()])


def compact_ts(when: datetime) -> str:
    """``20261206T214500Z``: the run id format, safe in keys on every OS."""
    return when.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


@dataclass(frozen=True)
class RunRef:
    site: str
    platform: str
    run_id: str

    @property
    def prefix(self) -> str:
        return f"{PREFIX}/runs/site={self.site}/platform={self.platform}/run={self.run_id}"

    def key(self, name: str) -> str:
        return f"{self.prefix}/{name}"


class BronzeStore:
    def __init__(self, storage: Storage):
        self.storage = storage

    # ------------------------------------------------------------ raw HTML

    @staticmethod
    def html_prefix(site: str, site_set_id: str) -> str:
        # The id comes from a scraped page and names a storage key: refuse anything but plain ids.
        if not is_safe_site_set_id(site_set_id) or not is_safe_site_set_id(site):
            raise ValueError(f"unsafe site or set id for a storage key: {site!r}, {site_set_id!r}")
        return f"{PREFIX}/html/site={site}/set_id={site_set_id}/"

    def put_html(self, site: str, site_set_id: str, fetched_at: datetime, html: bytes) -> str:
        """Store one fetched page (gzipped). Never overwrites: an existing key is kept."""
        key = f"{self.html_prefix(site, site_set_id)}fetched={compact_ts(fetched_at)}.html.gz"
        if self.storage.get(key) is None:
            data = gzip.compress(html, compresslevel=9, mtime=0)
            self.storage.put(key, data, content_type="text/html; charset=utf-8")
        return key

    def html_keys(self, site: str, site_set_id: str) -> list[str]:
        """Stored fetches of one set, oldest first (keys sort by fetch time)."""
        return self.storage.list(self.html_prefix(site, site_set_id))

    def read_html(self, key: str) -> str:
        data = self.storage.get(key)
        if data is None:
            raise FileNotFoundError(key)
        return gzip.decompress(data).decode("utf-8", "replace")  # as the live fetch decodes

    @staticmethod
    def fetched_at_from_key(key: str) -> datetime:
        stamp = key.rsplit("fetched=", 1)[1].removesuffix(".html.gz")
        return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)

    # ------------------------------------------------------------ run tables

    def write_table(self, run: RunRef, name: str, rows: list) -> dict:
        """Write one table as parquet; returns its manifest entry (path, rows, sha256)."""
        schema = arrow_schema(TABLES[name])
        table = pa.Table.from_pylist([asdict(r) for r in rows], schema=schema)
        buffer = io.BytesIO()
        pq.write_table(table, buffer, compression="zstd")
        data = buffer.getvalue()
        path = f"{name}.parquet"
        self.storage.put(run.key(path), data, content_type="application/vnd.apache.parquet")
        return {"path": path, "rows": len(rows), "sha256": hashlib.sha256(data).hexdigest()}

    def write_json(self, run: RunRef, name: str, payload: dict) -> None:
        data = json.dumps(payload, indent=2, sort_keys=True, default=str).encode("utf-8")
        self.storage.put(run.key(name), data, content_type="application/json")

    def commit(self, run: RunRef, manifest: dict) -> None:
        """Check every listed file, then write the manifest: the run becomes visible."""
        for name, entry in manifest.get("files", {}).items():
            data = self.storage.get(run.key(entry["path"]))
            if data is None or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise RuntimeError(f"{name} missing or changed in {run.prefix}; not committing")
            if pq.read_metadata(io.BytesIO(data)).num_rows != entry["rows"]:
                raise RuntimeError(f"{name} row count differs from the manifest; not committing")
        self.write_json(run, MANIFEST, manifest)

    # ------------------------------------------------------------ reading

    def committed_runs(self, site: str, platform: str) -> list[RunRef]:
        """Runs with a manifest, oldest first. Runs without one are aborted and ignored."""
        prefix = f"{PREFIX}/runs/site={site}/platform={platform}/"
        runs = []
        for key in self.storage.list(prefix):
            if key.endswith(f"/{MANIFEST}"):
                run_id = key.rsplit("/run=", 1)[1].split("/", 1)[0]
                runs.append(RunRef(site, platform, run_id))
        return sorted(runs, key=lambda r: r.run_id)

    def manifest(self, run: RunRef) -> dict:
        data = self.storage.get(run.key(MANIFEST))
        return json.loads(data) if data else {}

    def read_table(self, run: RunRef, name: str) -> pd.DataFrame:
        data = self.storage.get(run.key(f"{name}.parquet"))
        schema = arrow_schema(TABLES[name])
        table = pq.read_table(io.BytesIO(data)) if data else schema.empty_table()
        df = table.to_pandas()
        df["run_id"] = run.run_id
        return df

    def all_rows(self, site: str, platform: str, name: str) -> pd.DataFrame:
        """One table from every committed run, with a ``run_id`` column."""
        frames = [self.read_table(run, name) for run in self.committed_runs(site, platform)]
        if not frames:
            df = arrow_schema(TABLES[name]).empty_table().to_pandas()
            df["run_id"] = pd.Series(dtype="string")
            return df
        return pd.concat(frames, ignore_index=True)

    def current_view(self, site: str, platform: str) -> dict[str, pd.DataFrame]:
        """The bronze current view (contract part 5): per set, the rows from the run with the
        newest ``fetched_at``; ties go to the newest ``parser_version``, then ``run_id``."""
        sets = self.all_rows(site, platform, "sets")
        if sets.empty:
            return {
                "sets": sets,
                "set_links": self.all_rows(site, platform, "set_links").iloc[0:0],
                "tracklists": self.all_rows(site, platform, "tracklists").iloc[0:0],
            }
        newest = (
            sets.sort_values(["fetched_at", "parser_version", "run_id"])
            .groupby("set_id", as_index=False)
            .tail(1)
        )
        chosen = set(zip(newest["set_id"], newest["run_id"], strict=True))

        def pick(df: pd.DataFrame) -> pd.DataFrame:
            keep = [(s, r) in chosen for s, r in zip(df["set_id"], df["run_id"], strict=True)]
            return df[keep].reset_index(drop=True)

        return {
            "sets": newest.sort_values("set_id").reset_index(drop=True),
            "set_links": pick(self.all_rows(site, platform, "set_links")),
            "tracklists": pick(self.all_rows(site, platform, "tracklists")).sort_values(
                ["set_id", "track_position"], ignore_index=True
            ),
        }
