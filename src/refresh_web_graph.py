"""One command for the web graph: clean → silver → (pull state) → export → publish.

Each step is the same code as its own command (docs/pipeline_map.md has the stage-by-stage
detail); this only runs them in order and stops at the first failure.

    uv run python -m src.refresh_web_graph                       # everything, local fake buckets
    uv run python -m src.refresh_web_graph --skip-clean          # reuse the latest silver run
    uv run python -m src.refresh_web_graph --fresh-communities   # every few months
    uv run python -m src.refresh_web_graph --target s3           # Phase 3 (pulls state first)

Bronze (what the scrapers write) becomes silver deliberately, never by accident: check it first
(``uv run python -m src.check_bronze_clean``), then add ``--write-silver``:

    uv run python -m src.refresh_web_graph --raw-source bronze --write-silver --no-publish
    uv run python -m src.refresh_web_graph --raw-source bronze --s3 <bucket> --write-silver
    uv run python -m src.refresh_web_graph --raw-source bronze --s3 <bucket> --write-silver \\
        --silver-only                                            # what the build-silver job runs

Not included: scraping (separate jobs) and the legacy genre download and Graphistry plot
(live APIs; ``src.main`` runs those). Cleaning still writes the legacy cleaned files.
"""

import argparse
import sys

from src import export_web_graph, publish_graph
from src.clean_br_data import clean_data, load_no_split_names
from src.silver import write_silver_run
from src.silver_quality import QualityError, format_failures
from src.silver_sets import write_sets_run
from src.utils.data_loading import (
    PATHS,
    load_bronze_sources,
    load_raw_tracklists,
    tracklists_sources,
)

BRONZE = "bronze"


def load_clean_input(raw_source: str, s3_bucket: str | None = None):
    """``(raw rows, parsed tracks or None, lineage inputs)`` for the clean step.

    Bronze is loaded exactly as ``src.check_bronze_clean`` loads it (every 1001tracklists
    platform with data, de-duplicated by set), so the silver written is the data that was checked.
    """
    if raw_source != BRONZE:
        return load_raw_tracklists(raw_source), None, [raw_source]
    from src.scrapers.track_parser import parse_bronze_set_lists  # only bronze needs the parser

    storage = None
    if s3_bucket:
        from src.storage import S3Storage

        storage = S3Storage(s3_bucket)
    raw, manifests = load_bronze_sources(tracklists_sources(), storage=storage)
    return raw, parse_bronze_set_lists(raw, load_no_split_names()), manifests


def clean_step(raw_source: str, s3_bucket: str | None = None) -> bool:
    """Raw → cleaned → silver run (with data-quality checks). False if a critical check failed."""
    raw, parsed_tracks, inputs = load_clean_input(raw_source, s3_bucket)
    df = clean_data(raw, save_visualisation=False, parsed_tracks=parsed_tracks)
    try:
        run, written = write_silver_run(df, inputs=inputs)
    except QualityError as err:
        print(f"STOP: {err}\n{format_failures(err.results)}", file=sys.stderr)
        return False
    print(f"[clean] silver run={run.run_id} ({'written' if written else 'unchanged, reused'})")
    if warnings := format_failures(run.manifest.get("quality", {}).get("checks", [])):
        print(f"[clean] quality warnings:\n{warnings}")
    if raw_source == BRONZE:  # the legacy CSV has no set details
        return sets_step(df, inputs, s3_bucket)
    return True


def sets_step(tracks, inputs, s3_bucket: str | None = None) -> bool:
    """Bronze sets -> silver ``sets_table`` for the track rows just written (title, event,
    YouTube link per set: the web map's artist panel). False if a critical check failed."""
    storage = None
    if s3_bucket:
        from src.storage import S3Storage

        storage = S3Storage(s3_bucket)
    try:
        run, written = write_sets_run(tracks, inputs, storage=storage)
    except QualityError as err:
        print(f"STOP (sets table): {err}\n{format_failures(err.results)}", file=sys.stderr)
        return False
    print(f"[clean] sets run={run.run_id} ({'written' if written else 'unchanged, reused'})")
    if warnings := format_failures(run.manifest.get("quality", {}).get("checks", [])):
        print(f"[clean] sets quality warnings:\n{warnings}")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--raw-source",
        default=str(PATHS.raw.tracklist_1001_set_lists),
        help="path or URI of the legacy set lists (default), or 'bronze' for the scrapers' output",
    )
    parser.add_argument(
        "--s3",
        metavar="BUCKET",
        help="with --raw-source bronze: read the bronze the AWS scraper wrote in this bucket "
        "(terraform output private_bucket); nothing is downloaded",
    )
    parser.add_argument(
        "--write-silver",
        action="store_true",
        help="required with --raw-source bronze: allow a new silver run from bronze data "
        "(check first: uv run python -m src.check_bronze_clean)",
    )
    parser.add_argument("--skip-clean", action="store_true", help="reuse the latest silver run")
    parser.add_argument("--fresh-communities", action="store_true")
    parser.add_argument("--relayout", action="store_true")
    parser.add_argument("--target", choices=["local", "s3"], default="local")
    parser.add_argument(
        "--pull-state",
        action="store_true",
        help="start from the live graph's layout state (always on with --target s3)",
    )
    parser.add_argument("--no-publish", action="store_true", help="stop after the export")
    parser.add_argument(
        "--silver-only",
        action="store_true",
        help="stop after the silver run: no export or publish (the build-silver workflow)",
    )
    args = parser.parse_args(argv)
    if args.silver_only and args.skip_clean:
        parser.error("--silver-only and --skip-clean leave nothing to do")
    if args.s3 and args.raw_source != BRONZE:
        parser.error("--s3 needs --raw-source bronze")
    if args.raw_source == BRONZE and not args.skip_clean and not args.write_silver:
        parser.error(
            "bronze data would become a new silver run. Check it first (writes nothing): "
            "uv run python -m src.check_bronze_clean"
            + (f" --s3 {args.s3}" if args.s3 else "")
            + "; then rerun with --write-silver."
        )
    target = ["--target", args.target]

    if not args.skip_clean and not clean_step(args.raw_source, args.s3):
        return 1
    if args.silver_only:
        return 0
    if (args.pull_state or args.target == "s3") and publish_graph.main([*target, "pull-state"]):
        return 1
    flags = [f for f, on in [("--fresh-communities", args.fresh_communities),
                             ("--relayout", args.relayout)] if on]  # fmt: skip
    if export_web_graph.main(flags):
        return 1
    if args.no_publish:
        return 0
    if publish_graph.main([*target, "publish"]):
        return 1
    if args.target == "local":
        print("Next: cd web; npm run data:sync; npm run dev -- --mode published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
