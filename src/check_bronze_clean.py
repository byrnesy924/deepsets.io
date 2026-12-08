"""Check-only run of the clean job on bronze: nothing is written to silver.

    uv run python -m src.check_bronze_clean    # every 1001tracklists platform with data
    uv run python -m src.check_bronze_clean --platform BoilerRoom Mixmag
    uv run python -m src.check_bronze_clean --s3 <bucket>    # bronze the AWS scraper wrote

``--s3`` reads ``s3://<bucket>/bronze/`` (terraform output ``private_bucket``) with your AWS
profile; read-only, nothing is downloaded to ``data/``.

Steps: load the bronze current view -> parse the track strings (``track_parser``) -> clean
(``clean_data`` with ``parsed_tracks``; its side files go to a temporary folder) -> silver
quality checks against the latest silver run -> compare the sets that are also in silver ->
build the web graph in memory and run the graph contract checks. Prints a report and exits 1
on a critical failure. Reads silver; never writes it.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # the clean job calls plt.show(); never open a window in a check

import pandas as pd  # noqa: E402

import src.clean_br_data as cbd  # noqa: E402
from src.graph_contract import find_problems  # noqa: E402
from src.scrapers.track_parser import parse_bronze_set_lists  # noqa: E402
from src.silver import latest_silver_run  # noqa: E402
from src.silver_quality import check_quality, has_critical_failure  # noqa: E402
from src.utils.data_loading import ProjectPaths, load_bronze_sources, tracklists_sources  # noqa: E402

SET_KEY = ["DJ", "Date"]  # how silver (legacy CSV) and bronze rows name a set


@contextmanager
def scratch_paths():
    """Point the clean job's side outputs (preprocessed CSV, fuzzy pairs) at a temp folder."""
    with tempfile.TemporaryDirectory(prefix="bronze_check_") as tmp:
        paths = ProjectPaths(root=Path(tmp))
        paths.processed.dir.mkdir(parents=True)
        saved, cbd.PATHS = cbd.PATHS, paths
        try:
            yield paths
        finally:
            cbd.PATHS = saved


def _artist_sets(df: pd.DataFrame) -> pd.Series:
    """Per (DJ, Date): the set of every artist-column name."""
    cols = list(df.filter(regex=r"^Artist\d+$").columns)
    long = df[SET_KEY + cols].melt(id_vars=SET_KEY, value_name="name").dropna(subset=["name"])
    return long.groupby(SET_KEY)["name"].agg(lambda s: set(s.str.casefold()))


def compare_with_silver(bronze: pd.DataFrame, silver: pd.DataFrame) -> dict:
    """Sets present in both: row counts and artist overlap (bronze vs silver)."""
    b_rows, s_rows = bronze.groupby(SET_KEY).size(), silver.groupby(SET_KEY).size()
    both = b_rows.index.intersection(s_rows.index)
    if both.empty:
        return {"sets_in_both": 0}
    b_art, s_art = _artist_sets(bronze), _artist_sets(silver)
    jaccard = [
        len(b_art.get(k, set()) & s_art.get(k, set()))
        / max(len(b_art.get(k, set()) | s_art.get(k, set())), 1)
        for k in both
    ]
    rows = pd.DataFrame({"bronze": b_rows[both], "silver": s_rows[both]})
    return {
        "sets_in_both": len(both),
        "sets_only_in_bronze": len(b_rows.index.difference(s_rows.index)),
        "rows_bronze_vs_silver": f"{int(rows.bronze.sum())} vs {int(rows.silver.sum())}",
        "sets_with_more_rows_in_bronze": int((rows.bronze > rows.silver).sum()),
        "sets_with_fewer_rows_in_bronze": int((rows.bronze < rows.silver).sum()),
        "artist_overlap_median": round(float(pd.Series(jaccard).median()), 3),
        "sets_artist_overlap_below_0.5": int(sum(j < 0.5 for j in jaccard)),
    }


def run_check(
    platforms: list[str] | None = None, root: Path | None = None, *, storage=None
) -> dict:
    sources = [s for s in tracklists_sources() if platforms is None or s[1].lower() in platforms]
    raw, manifests = load_bronze_sources(sources, root, storage=storage)
    parsed = parse_bronze_set_lists(raw, cbd.load_no_split_names())
    with scratch_paths():
        df = cbd.clean_data(raw, save_visualisation=False, parsed_tracks=parsed)

    latest = latest_silver_run()
    quality = check_quality(df, previous_rows=latest.manifest["rows"] if latest else None)
    report = {
        "bronze_read_from": f"s3://{storage.bucket}" if storage is not None else "local",
        "bronze_runs_read": len(manifests),
        "platforms": df["platforms"].value_counts().to_dict(),
        "rows": len(df),
        "sets": int(df.groupby(SET_KEY).ngroups),
        "parse_used": df["track_parse_confidence"].value_counts(dropna=False).to_dict(),
        "rows_with_featured_artists": int(df["FeaturedArtists"].notna().sum()),
        "silver_quality": quality,
        "silver_critical_failure": has_critical_failure(quality),
    }
    if latest is not None:
        silver = pd.read_parquet(latest.data_path)
        report["silver_run_compared"] = latest.run_id
        report["vs_silver"] = compare_with_silver(df, silver)

    from src.export_web_graph import build_web_graph  # heavy imports (igraph, leiden)

    payload = build_web_graph(df)
    report["graph"] = {
        "nodes": len(payload.get("nodes", [])),
        "edges": len(payload.get("edges", [])),
        "contract_problems": find_problems(payload),
    }
    return report


def _print(report: dict) -> None:
    for key, value in report.items():
        if key == "silver_quality":
            print("silver_quality:")
            for c in value:
                failed = "FAIL" if c["severity"] == "critical" else "warn"
                mark = "ok  " if c["passed"] else failed
                detail = f" ({c['detail']})" if c.get("detail") else ""
                print(f"  {mark} {c['check']}: {c['value']}{detail}")
        elif isinstance(value, dict):
            print(f"{key}:")
            for k, v in value.items():
                print(f"  {k}: {v}")
        else:
            print(f"{key}: {value}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--platform", nargs="+", help="platform names (default: all with data)")
    parser.add_argument("--s3", metavar="BUCKET", help="read bronze from this S3 bucket")
    args = parser.parse_args(argv)
    platforms = [p.lower() for p in args.platform] if args.platform else None
    storage = None
    if args.s3:
        from src.storage import S3Storage

        storage = S3Storage(args.s3)
    report = run_check(platforms, storage=storage)
    _print(report)
    failed = report["silver_critical_failure"] or report["graph"]["contract_problems"]
    print("RESULT:", "FAIL" if failed else "PASS (nothing written to silver)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
