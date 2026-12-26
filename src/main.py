"""Analytics pipeline: raw tracklists -> clean -> genres -> graph -> Graphistry.

Scraping is NOT run here. The scrapers in ``src/scrapers`` are separate jobs (scheduled on
AWS) that publish raw set lists; this pipeline only reads them via ``load_raw_tracklists``.

    uv run python -m src.main                                  # local data/raw/ file
    uv run python -m src.main --raw-source s3://bucket/key.csv # any pandas-readable URI
    uv run python -m src.main --raw-source bronze --write-silver             # local bronze
    uv run python -m src.main --raw-source bronze --s3 <bucket> --write-silver  # S3 bronze
"""

import argparse
import logging

import graphistry

from src.clean_br_data import clean_data, load_no_split_names
from src.genre_download_script import discogs_functional_flow, spotify_functional_flow
from src.network_analytics import assign_communities, create_edglist, register_graphistry
from src.scrapers.track_parser import parse_bronze_set_lists
from src.silver import write_silver_run
from src.silver_quality import format_failures
from src.silver_sets import write_sets_run
from src.utils.data_loading import PATHS, load_bronze_set_lists, load_raw_tracklists

logger = logging.getLogger(__name__)
logging.basicConfig(
    filename="main.log",
    level=logging.WARNING,
    format="%(asctime)s - %(levelname)s - %(message)s",
    filemode="w",
)

# Reading for community detection
# https://arxiv.org/html/2309.11798v4; https://www.nature.com/articles/s41598-019-41695-z;


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the analytics pipeline on scraped set lists.")
    parser.add_argument(
        "--raw-source",
        default=PATHS.raw.tracklist_1001_set_lists,
        help=(
            "Path or URI of scraped set lists (default: PATHS.raw.tracklist_1001_set_lists), "
            "or 'bronze' for the bronze current view in data/raw/bronze/"
        ),
    )
    parser.add_argument(
        "--write-silver",
        action="store_true",
        help=(
            "required with --raw-source bronze: allow a new silver run from bronze data. "
            "Check first with: uv run python -m src.check_bronze_clean"
        ),
    )
    parser.add_argument(
        "--s3",
        metavar="BUCKET",
        help=(
            "with --raw-source bronze: read the bronze the AWS scraper wrote in this bucket "
            "(terraform output private_bucket) instead of data/raw/bronze/; nothing is downloaded"
        ),
    )
    args = parser.parse_args()
    if args.s3 and str(args.raw_source) != "bronze":
        parser.error("--s3 needs --raw-source bronze")
    return args


if __name__ == "__main__":
    args = parse_args()
    if str(args.raw_source) == "bronze" and not args.write_silver:
        raise SystemExit(
            "Bronze data would become a new silver run. Check it first (writes nothing): "
            "uv run python -m src.check_bronze_clean"
            + (f" --s3 {args.s3}" if args.s3 else "")
            + "; then rerun with --write-silver."
        )
    register_graphistry()

    parsed_tracks = None
    if str(args.raw_source) == "bronze":
        storage = None
        if args.s3:
            from src.storage import S3Storage

            storage = S3Storage(args.s3)
        # Inputs are the bronze run manifests read (s3:// URIs for S3), kept as silver lineage.
        raw_df, inputs = load_bronze_set_lists(storage=storage)
        # Parse the track strings of exactly these rows (never a stale tracks_parsed file).
        parsed_tracks = parse_bronze_set_lists(raw_df, load_no_split_names())
        parsed_tracks.to_parquet(PATHS.processed.tracks_parsed, index=False)
    else:
        raw_df, inputs = load_raw_tracklists(args.raw_source), [args.raw_source]
    logger.info(f"Loaded raw tracklists: {raw_df.shape}")
    df = clean_data(raw_df, save_visualisation=True, parsed_tracks=parsed_tracks)
    # Versioned silver snapshot (input to src.export_web_graph); legacy parquet still written.
    silver_run, written = write_silver_run(df, inputs=inputs)
    print(f"Silver run={silver_run.run_id} ({'written' if written else 'unchanged, reused'})")
    if warnings := format_failures(silver_run.manifest.get("quality", {}).get("checks", [])):
        print(f"Silver quality warnings:\n{warnings}")
    if str(args.raw_source) == "bronze":
        # One row per set (title, event, YouTube link...) for the web map's artist panel.
        sets_run, written = write_sets_run(df, inputs, storage=storage)
        print(
            f"Silver sets run={sets_run.run_id} ({'written' if written else 'unchanged, reused'})"
        )
        if warnings := format_failures(sets_run.manifest.get("quality", {}).get("checks", [])):
            print(f"Silver sets quality warnings:\n{warnings}")

    # number of missing genres - whether it is worth getting these from the beatport API
    print(df.isnull().sum())

    # Genre Data
    # df = discogs_functional_flow(df=df)
    # df = spotify_functional_flow(df=df)

    # Graph Analytics
    df_of_edges, df_of_nodes = create_edglist(df=df)
    df_of_edges, df_of_nodes = assign_communities(df_of_edges, df_of_nodes)

    # TODO - Natural language processing of genres for each community

    colour_pallete = ["black", "#fdae6b", "#fee6ce"]
    # Graph analytics with graphistry
    g = (
        graphistry.edges(df_of_edges, "Source", "Target")
        .nodes(df_of_nodes, "Node")
        .encode_point_color("LouvainCommunity", palette=colour_pallete, as_continuous=True)
        .encode_edge_color("LouvainCommunity", palette=colour_pallete, as_continuous=True)
        .encode_point_icon("LouvainCommunity")
        .scene_settings(
            menu=False,
            info=False,
            show_arrows=False,
            point_size=0.7,
            edge_curvature=0.0,
            edge_opacity=0.5,
            point_opacity=0.9,
        )
        .addStyle(bg={"color": "white"})
    )

    url = g.plot()
    print(url)
