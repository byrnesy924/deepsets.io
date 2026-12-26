"""Silver layer: immutable, versioned snapshots of the cleaned set-list table.

Layout (docs/backend_deisgn.md, "Data layers" and "Storage"), under ``data/processed/`` locally
and ``s3://<private-bucket>/`` later (uploaded with ``aws s3 sync``; run folders never change):

    silver/<table>/run=<runId>/data.parquet
    silver/<table>/run=<runId>/_manifest.json   written last: the commit marker

Tables: ``cleaned_boiler_room_data`` (one row per track played; the default) and
``sets_table`` (one row per set, ``src/silver_sets.py``).

A run without ``_manifest.json`` is incomplete (the writer crashed) and is ignored by readers.
Re-cleaning identical data does not create a new run: the latest run is reused.
"""

import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import numpy as np
import pandas as pd

from src.silver_quality import QualityError, check_quality, has_critical_failure
from src.utils.data_loading import PATHS

TABLE = "cleaned_boiler_room_data"
DATA_FILE = "data.parquet"
MANIFEST_FILE = "_manifest.json"
DEFAULT_ROOT = PATHS.processed.dir


@dataclass(frozen=True)
class SilverRun:
    run_id: str
    path: Path  # the run=<runId> folder
    manifest: dict

    @property
    def data_path(self) -> Path:
        return self.path / DATA_FILE


def make_run_id(now: datetime | None = None) -> str:
    """UTC time in compact ISO, e.g. ``20261129T204500Z`` (same format as bronze runs and
    ``graphVersion``): sorts by time and is safe as a folder name on every OS."""
    return (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def content_sha256(df: pd.DataFrame) -> str:
    """Hash of the table's contents (column names, dtypes, values), not of the parquet bytes:
    parquet files can differ between pyarrow versions even when the data is identical."""
    h = hashlib.sha256()
    h.update(json.dumps([str(c) for c in df.columns]).encode("utf-8"))
    h.update(json.dumps([str(t) for t in df.dtypes]).encode("utf-8"))
    h.update(pd.util.hash_pandas_object(_hashable(df), index=False).to_numpy().tobytes())
    return h.hexdigest()


def _hashable(df: pd.DataFrame) -> pd.DataFrame:
    """Object columns holding lists/arrays/dicts (e.g. parquet list columns) can't be hashed by
    pandas; swap them for a stable JSON string. Other columns are left untouched."""

    def _norm(v):
        if isinstance(v, np.ndarray):
            return v.tolist()
        return v

    out = df
    for col in df.columns[[dt == "object" for dt in df.dtypes.astype(str)]]:
        if df[col].map(lambda v: isinstance(v, (np.ndarray, list, dict, set))).any():
            if out is df:
                out = df.copy()
            out[col] = df[col].map(lambda v: json.dumps(_norm(v), default=str, sort_keys=True))
    return out


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def redact_uri(source: str | Path) -> str:
    """The URI with anything secret removed, for the manifest (which is stored and published).

    Drops credentials (``user:password@``), the query string (a presigned URL's signature, an API
    token) and the fragment. ``s3://bucket/key``, local paths and anything without ``://`` are
    unchanged: the scheme, host and path are what a lineage record needs."""
    text = str(source)
    if "://" not in text:
        return text
    try:
        parts = urlsplit(text)
    except ValueError:
        return "<unparseable uri>"
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, "", ""))


def describe_input(source: str | Path, project_root: Path = PATHS.root) -> dict:
    """Lineage record for one input: its URI, plus size and hash when it is a local file.

    Local files inside the project are recorded relative to it, with forward slashes
    (``data/raw/…``), so the same input gives the same record on any machine or in CI. A URI is
    recorded without credentials, query string or fragment (``redact_uri``)."""
    path = Path(source)
    if "://" in str(source) or not path.is_file():
        return {"uri": redact_uri(source)}
    resolved = path.resolve()
    uri = (
        resolved.relative_to(project_root.resolve()).as_posix()
        if resolved.is_relative_to(project_root.resolve())
        else resolved.as_posix()
    )
    return {"uri": uri, "bytes": path.stat().st_size, "sha256": file_sha256(path)}


def git_revision() -> dict:
    """Commit of the code that produced the run. ``gitDirty`` looks at ``src/`` only, since
    tracked data files under ``data/`` are often modified locally."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "src"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return {"gitCommit": None, "gitDirty": None}
    return {"gitCommit": commit, "gitDirty": bool(dirty)}


def table_dir(root: Path = DEFAULT_ROOT, table: str = TABLE) -> Path:
    return root / "silver" / table


def list_silver_runs(root: Path = DEFAULT_ROOT, table: str = TABLE) -> list[SilverRun]:
    """Committed runs (those with a manifest), oldest first."""
    runs = []
    for manifest_path in sorted(table_dir(root, table).glob(f"run=*/{MANIFEST_FILE}")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        runs.append(SilverRun(manifest["runId"], manifest_path.parent, manifest))
    return runs


def latest_silver_run(root: Path = DEFAULT_ROOT, table: str = TABLE) -> SilverRun | None:
    runs = list_silver_runs(root, table)
    return runs[-1] if runs else None


def get_silver_run(run_id: str, root: Path = DEFAULT_ROOT, table: str = TABLE) -> SilverRun:
    for run in list_silver_runs(root, table):
        if run.run_id == run_id:
            return run
    raise FileNotFoundError(f"No committed silver run {run_id} under {table_dir(root, table)}")


def write_silver_run(
    df: pd.DataFrame,
    inputs: list[str | Path],
    root: Path = DEFAULT_ROOT,
    now: datetime | None = None,
    *,
    table: str = TABLE,
    quality_check: Callable[[pd.DataFrame, int | None], list[dict]] = check_quality,
) -> tuple[SilverRun, bool]:
    """Write ``df`` as a new run of silver ``table``, unless its contents equal the latest run's.

    Data-quality checks (``quality_check``; the track table's are in ``src/silver_quality.py``)
    run first: a critical failure raises ``QualityError`` and writes nothing; all results go
    into the manifest's ``quality`` block.

    Returns ``(run, written)``; ``written`` is False when the latest run was reused.
    """
    sha = content_sha256(df)
    latest = latest_silver_run(root, table)
    if latest is not None and latest.manifest.get("contentSha256") == sha:
        return latest, False  # identical data: already checked when that run was written

    quality = quality_check(df, latest.manifest["rows"] if latest else None)
    if has_critical_failure(quality):
        raise QualityError(quality)

    run_id = make_run_id(now)
    run_dir = table_dir(root, table) / f"run={run_id}"
    if (run_dir / MANIFEST_FILE).exists():
        raise FileExistsError(f"Silver run {run_id} already exists (two runs in one second?)")
    run_dir.mkdir(parents=True, exist_ok=True)

    df.to_parquet(run_dir / DATA_FILE, index=False)
    manifest = {
        "runId": run_id,
        "table": table,
        "rows": len(df),
        "columns": [str(c) for c in df.columns],
        "contentSha256": sha,
        "dataSha256": file_sha256(run_dir / DATA_FILE),
        "inputs": [describe_input(s) for s in inputs],
        **git_revision(),
        "quality": {"previousRunId": latest.run_id if latest else None, "checks": quality},
    }
    # Commit marker last, written atomically: readers never see a half-written manifest.
    tmp = run_dir / f"{MANIFEST_FILE}.tmp"
    tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    tmp.replace(run_dir / MANIFEST_FILE)
    return SilverRun(run_id, run_dir, manifest), True
