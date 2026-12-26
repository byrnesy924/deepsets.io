"""Central registry of every file path the pipeline reads from or writes to.

All paths are resolved from the project root (not the current working directory), so
scripts behave the same regardless of where they are launched from.

Usage:
    from src.utils.data_loading import PATHS

    df = pd.read_csv(PATHS.raw.tracklist_1001_set_lists)
    df.to_csv(PATHS.processed.cleaned_boiler_room_data_csv, index=False)

For tests, build an isolated instance: ``ProjectPaths(root=tmp_path)``.
"""

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class RawDataPaths:
    """Files in ``data/raw/``."""

    dir: Path

    @property
    def tracklist_1001_set_lists(self) -> Path:
        """Output of the 1001tracklists crawler; input to cleaning."""
        return self.dir / "1001_tracklist_set_lists.csv"

    @property
    def live_tracklist_set_lists(self) -> Path:
        """Output of the livetracklist crawler."""
        return self.dir / "live_tracklist_set_lists.csv"


@dataclass(frozen=True)
class ProcessedDataPaths:
    """Files in ``data/processed/``."""

    dir: Path

    @property
    def cleaned_boiler_room_data_csv(self) -> Path:
        """Cleaned data (csv)."""
        return self.dir / "cleaned_boiler_room_data.csv"

    @property
    def cleaned_boiler_room_data_parquet(self) -> Path:
        """Cleaned data (parquet); input to genre download and network analytics."""
        return self.dir / "cleaned_boiler_room_data.parquet"

    @property
    def cleaned_boiler_room_data_with_genre(self) -> Path:
        """Cleaned data enriched with Discogs/Spotify genres."""
        return self.dir / "cleaned_boiler_room_data_with_genre.parquet"

    @property
    def preprocessed_br_data(self) -> Path:
        """Intermediate output of cleaning (before fuzzy artist matching)."""
        return self.dir / "preprocessed_br_data.csv"

    @property
    def fuzzy_matching(self) -> Path:
        """Artist pairs with string similarity > 65, for manual review."""
        return self.dir / "FuzzyMatching.csv"

    @property
    def spotify_search_cache(self) -> Path:
        """Checkpoint of Spotify track searches: (artist, track) -> artist IDs or null."""
        return self.dir / "spotify_search_cache.json"

    @property
    def spotify_artist_genres_cache(self) -> Path:
        """Checkpoint of Spotify artist lookups: artist ID -> genres."""
        return self.dir / "spotify_artist_genres_cache.json"

    @property
    def discogs_search_cache(self) -> Path:
        """Checkpoint of Discogs release searches: (artist, track) -> genres or null."""
        return self.dir / "discogs_search_cache.json"

    @property
    def web_graph(self) -> Path:
        """Graph contract v1 for the web front end (src/export_web_graph.py)."""
        return self.dir / "web" / "graph.v1.json"

    @property
    def web_sets(self) -> Path:
        """Sets behind each artist, published next to the graph (src/web_sets.py)."""
        return self.dir / "web" / "graph.v1.sets.json"

    @property
    def web_plays(self) -> Path:
        """Folder of plays shards behind the graph's edges (src/web_plays.py)."""
        return self.dir / "web" / "plays"

    @property
    def web_graph_manifest(self) -> Path:
        """Lineage of the exported graph (silver run, flags, stability); uploaded on publish."""
        return self.dir / "web" / "graph.v1.manifest.json"

    @property
    def web_layout_state(self) -> Path:
        """Previous layout (island keys and positions) so data refreshes keep the map stable."""
        return self.dir / "web" / "layout_state.json"

    @property
    def tracks_parsed(self) -> Path:
        """Bronze track strings split into artists, title, remixers, labels
        (``src/scrapers/track_parser.py``)."""
        return self.dir / "tracks_parsed.parquet"

    @property
    def tracks_parsed_review(self) -> Path:
        """Low-confidence rows of ``tracks_parsed``, for a human to check."""
        return self.dir / "tracks_parsed_review.csv"


@dataclass(frozen=True)
class ResourcePaths:
    """Hand-maintained, version-controlled inputs in ``src/resources/``."""

    dir: Path

    @property
    def no_split_names(self) -> Path:
        """Names containing '&', 'and', 'x' or 'B2B' that must not be split (one per line)."""
        return self.dir / "no_split_names.txt"

    @property
    def artist_merge_overrides(self) -> Path:
        """Fuzzy-merge overrides: {"never": [[a, b], ...], "always": [[a, b], ...]}."""
        return self.dir / "artist_merge_overrides.json"


@dataclass(frozen=True)
class ScraperCachePaths:
    """Locally cached HTML from 1001tracklists (the site rate-limits requests)."""

    root: Path

    @property
    def tracklist_html_dir(self) -> Path:
        """One cached HTML file per set."""
        return self.root / "1001_tracklist_htmls"

    @property
    def boiler_room_index_html(self) -> Path:
        """Manually saved Boiler Room index page (fallback when the request fails)."""
        return self.root / "1001Tracklist-BR-Index.html"

    def tracklist_html(self, set_file_stem: str) -> Path:
        """Cached HTML file for a single set."""
        return self.tracklist_html_dir / f"{set_file_stem}.html"


@dataclass(frozen=True)
class ImagePaths:
    """Figures in ``Images/``."""

    dir: Path

    @property
    def similarity_histogram(self) -> Path:
        return self.dir / "histogram_of_similarity_values.png"

    @property
    def similarity_histogram_tail(self) -> Path:
        return self.dir / "tail_of_histogram.png"


@dataclass(frozen=True)
class ProjectPaths:
    """Top-level container for all project paths."""

    root: Path = PROJECT_ROOT

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def raw(self) -> RawDataPaths:
        return RawDataPaths(dir=self.data_dir / "raw")

    @property
    def processed(self) -> ProcessedDataPaths:
        return ProcessedDataPaths(dir=self.data_dir / "processed")

    @property
    def resources(self) -> ResourcePaths:
        return ResourcePaths(dir=self.root / "src" / "resources")

    @property
    def scraper_cache(self) -> ScraperCachePaths:
        return ScraperCachePaths(root=self.root)

    @property
    def images(self) -> ImagePaths:
        return ImagePaths(dir=self.root / "Images")

    @property
    def env_file(self) -> Path:
        """Credentials for Graphistry, Spotify and Discogs."""
        return self.root / ".env"


PATHS = ProjectPaths()


def load_raw_tracklists(source: str | Path | None = None) -> pd.DataFrame:
    """Load scraped 1001tracklists set lists: the entry point of the analytics pipeline.

    Scraping is a separate job (``src/scrapers``); analytics only reads its output. ``source``
    is a local path or any URI pandas can read (e.g. ``s3://bucket/raw/sets.parquet`` with
    ``s3fs`` installed), so the scraper can move to a scheduled AWS job without changing callers.
    Defaults to ``PATHS.raw.tracklist_1001_set_lists``.
    """
    source = PATHS.raw.tracklist_1001_set_lists if source is None else source
    if isinstance(source, Path) and not source.is_file():
        raise FileNotFoundError(
            f"Raw tracklists not found at {source}. The scraper now writes bronze "
            "(uv run python -m src.scrapers.cli run --platform BoilerRoom); "
            "read it with: uv run python -m src.main --raw-source bronze"
        )
    if str(source).endswith(".parquet"):
        return pd.read_parquet(source)
    return pd.read_csv(source)


# Legacy column -> bronze column (docs/web_scraper_design.md, bronze contract part 5).
BRONZE_TO_LEGACY = {
    "name_raw": "TrackName",
    "artist_raw": "Artist",
    "genre_raw": "Genre",
    "track_position": "Number",
    "dj_raw": "DJ",
    "set_date": "Date",
}


def load_bronze_set_lists(
    root: Path | None = None,
    site: str = "1001tracklists",
    platform: str = "BoilerRoom",
    *,
    storage=None,
) -> tuple[pd.DataFrame, list[Path | str]]:
    """The bronze current view as the legacy set-list columns ``clean_br_data`` expects.

    Reads local bronze under ``root`` (default ``data/raw/``), or any ``storage`` from
    ``src/storage.py``, e.g. ``S3Storage(bucket)`` for the bronze the AWS scraper writes.
    Returns the frame (legacy columns first, then ``set_id``, ``site``, ``platform``,
    ``set_url`` and the bronze track columns) and the manifests of the bronze runs read, for
    the silver lineage record: local paths, or ``s3://bucket/key`` strings.
    """
    from src.scrapers.bronze_store import MANIFEST, BronzeStore, RunRef
    from src.storage import LocalStorage

    root = PATHS.raw.dir if root is None else Path(root)
    store = BronzeStore(storage or LocalStorage(root))
    where = f"s3://{storage.bucket}" if hasattr(storage, "bucket") else str(root)
    view = store.current_view(site, platform)
    if view["sets"].empty:
        raise FileNotFoundError(
            f"No committed bronze runs for {site}/{platform} under {where}. Run: "
            "uv run python -m src.scrapers.cli run --platform " + platform
        )
    sets = view["sets"][["set_id", "site", "platform", "set_url", "dj_raw", "set_date"]]
    df = view["tracklists"].drop(columns=["run_id"]).merge(sets, on="set_id", how="inner")
    df = df.rename(columns=BRONZE_TO_LEGACY)
    df["Date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
    legacy = list(BRONZE_TO_LEGACY.values())
    df = df[legacy + [c for c in df.columns if c not in legacy]]
    run_ids = sorted(set(view["sets"]["run_id"]))
    keys = [RunRef(site, platform, r).key(MANIFEST) for r in run_ids]
    manifests = (
        [f"{where}/{k}" for k in keys] if hasattr(storage, "bucket") else [root / k for k in keys]
    )
    return df.reset_index(drop=True), manifests


def load_bronze_set_details(
    sources: list[tuple[str, str]] | None = None, root: Path | None = None, *, storage=None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The bronze current view's ``sets`` and ``set_links`` for the silver sets table
    (``src/silver_sets.py``), over the same ``(site, platform)`` pairs and with the same
    de-duplication as ``load_bronze_sources`` (default: every 1001tracklists platform), so the
    sets table holds exactly the sets of the track table built next to it. ``sets`` gains
    ``platforms``; pairs with no committed runs are skipped."""
    from src.scrapers.bronze_store import BronzeStore
    from src.storage import LocalStorage

    root = PATHS.raw.dir if root is None else Path(root)
    store = BronzeStore(storage or LocalStorage(root))
    sets, links = [], []
    for site, platform in sources if sources is not None else tracklists_sources():
        view = store.current_view(site, platform)
        if view["sets"].empty:
            continue
        sets.append(view["sets"])
        links.append(view["set_links"])
    if not sets:
        raise FileNotFoundError("No committed bronze runs to build the sets table from")
    kept = dedupe_bronze_sets(pd.concat(sets, ignore_index=True))
    all_links = pd.concat(links, ignore_index=True).drop(columns="run_id", errors="ignore")
    # A set listed under two platforms has the same page, so the same links: keep one copy.
    all_links = all_links.drop_duplicates(["set_id", "link_type", "media_id", "url"])
    return kept, all_links[all_links["set_id"].isin(kept["set_id"])].reset_index(drop=True)


def tracklists_sources() -> list[tuple[str, str]]:
    """``(site, platform)`` for every 1001tracklists platform (src/scrapers/platforms.py)."""
    from src.scrapers.platforms import PLATFORMS

    return [(p.site, p.platform) for p in PLATFORMS]


def ryser_sources() -> list[tuple[str, str]]:
    """``(site, platform)`` for every ryser.id platform (src/scrapers/sites/ryser.py)."""
    from src.scrapers.sites import ryser

    return [(p.site, p.platform) for p in ryser.PLATFORMS]


def dedupe_bronze_sets(df: pd.DataFrame) -> pd.DataFrame:
    """One copy of each ``set_id``, with every platform it was listed under in ``platforms``.

    A set can sit in more than one platform's runs, e.g. a ryser.id "Awakenings ADE" set found
    by both the ``ADE`` and the ``Awakenings`` searches. The copy kept is the one under the
    alphabetically first platform, so the result does not depend on load order. This is
    within one site; the same set on two sites is matched in silver (scraper design, stage 6).
    """
    if df.empty:
        return df.assign(platforms=pd.Series(dtype="object"))
    listed = df.groupby("set_id")["platform"].agg(lambda s: "|".join(sorted(set(s))))
    first = df.groupby("set_id")["platform"].transform("min")
    out = df[df["platform"] == first].copy()
    out["platforms"] = out["set_id"].map(listed)
    return out.reset_index(drop=True)


def load_bronze_sources(
    sources: list[tuple[str, str]], root: Path | None = None, *, storage=None
) -> tuple[pd.DataFrame, list[Path | str]]:
    """``load_bronze_set_lists`` over several ``(site, platform)`` pairs, de-duplicated by set.

    Pairs with no committed runs are skipped; at least one must have data. Returns the frame
    (same columns plus ``platforms``) and every manifest read, for the silver lineage record.
    """
    frames, manifests, missing = [], [], []
    for site, platform in sources:
        try:
            df, read = load_bronze_set_lists(root, site, platform, storage=storage)
        except FileNotFoundError:
            missing.append(f"{site}/{platform}")
            continue
        frames.append(df)
        manifests.extend(read)
    if not frames:
        raise FileNotFoundError(f"No committed bronze runs for any of: {', '.join(missing)}")
    return dedupe_bronze_sets(pd.concat(frames, ignore_index=True)), manifests
