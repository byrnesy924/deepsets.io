"""Per-page fetch timeline of one scraper run, committed or not (from ``_work/fetch/*.json``).

    uv run python -m src.scrapers.fetch_timeline --s3 <bucket> --run-id 20261208T230651Z
    uv run python -m src.scrapers.fetch_timeline --run-id <id> --platform Mixmag   # local bronze

Prints outcome x HTTP status counts, the first failure, contiguous blocks of the same outcome
(one block of failures = a limit or a block; scattered = throttling), the gap between pages,
and pages per hour. Fetch metadata only, no tracklist data; makes no requests to the site.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

from src.scrapers.bronze_store import RunRef
from src.utils.data_loading import PATHS


def load_fetch_rows(storage, run: RunRef) -> pd.DataFrame:
    keys = [k for k in storage.list(run.key("_work/fetch/")) if k.endswith(".json")]
    if not keys:
        raise FileNotFoundError(f"No fetch records under {run.key('_work/fetch/')}")
    df = pd.DataFrame([json.loads(storage.get(k)) for k in keys])
    df["fetched_at"] = pd.to_datetime(df["fetched_at"], utc=True)
    df = df.sort_values("fetched_at").reset_index(drop=True)
    df["page"] = df.index + 1
    return df


def segments(df: pd.DataFrame) -> pd.DataFrame:
    """Contiguous runs of pages with the same outcome and HTTP status."""
    label = df["outcome"] + " " + df["http_status"].astype("Int64").astype(str)
    seg = (label != label.shift()).cumsum()
    out = df.groupby(seg).agg(
        outcome=("outcome", "first"),
        status=("http_status", "first"),
        first_page=("page", "min"),
        last_page=("page", "max"),
        start=("fetched_at", "min"),
        end=("fetched_at", "max"),
    )
    out["pages"] = out["last_page"] - out["first_page"] + 1
    return out.reset_index(drop=True)


def report(df: pd.DataFrame) -> str:
    lines = [f"pages: {len(df)}  from {df.fetched_at.min()} to {df.fetched_at.max()}", ""]
    lines += ["outcome x http_status:"]
    counts = df.groupby(["outcome", "http_status"], dropna=False).size()
    lines += [counts.to_string(), ""]
    bad = df[df["outcome"] != "ok"]
    if not bad.empty:
        first = bad.iloc[0]
        ok_after = int(((df["page"] > first.page) & (df["outcome"] == "ok")).sum())
        lines += [
            f"first non-ok: page {first.page} at {first.fetched_at} "
            f"({first.outcome} {first.http_status}); ok pages after it: {ok_after}",
            "",
        ]
    seg = segments(df)
    lines += [f"segments: {len(seg)} (the 40 longest, in page order)"]
    lines += [seg.nlargest(40, "pages").sort_values("first_page").to_string(index=False), ""]
    gap = df["fetched_at"].diff().dt.total_seconds()
    lines += ["seconds between pages, by the page's outcome (~11 s healthy, ~220 s retrying):"]
    lines += [gap.groupby(df["outcome"]).describe()[["count", "50%", "max"]].round(0).to_string()]
    hourly = pd.crosstab(df["fetched_at"].dt.floor("1h"), df["outcome"])
    lines += ["", "pages per hour by outcome:", hourly.to_string()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--platform", default="BoilerRoom")
    parser.add_argument("--site", default="1001tracklists")
    parser.add_argument("--s3", metavar="BUCKET", help="read from this bucket (default: local)")
    parser.add_argument("--root", type=Path, default=PATHS.raw.dir, help="local bronze root")
    args = parser.parse_args(argv)
    if args.s3:
        from src.storage import S3Storage

        storage = S3Storage(args.s3)
    else:
        from src.storage import LocalStorage

        storage = LocalStorage(args.root)
    print(report(load_fetch_rows(storage, RunRef(args.site, args.platform, args.run_id))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
