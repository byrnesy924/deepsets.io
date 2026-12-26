"""Silver ``sets_table``: one row per set, the metadata the web map shows for a set.

Built from the same bronze current view as the track table (``cleaned_boiler_room_data``) and
written right after it as its own silver table (``src/silver.py``), by ``src.refresh_web_graph``
(the build-silver workflow) and ``src.main``, both with ``--raw-source bronze``::

    silver/sets_table/run=<runId>/data.parquet + _manifest.json

Joins to the track table on ``set_id``, or on ``DJ`` + ``date``: ``DJ`` and ``DJ0``, ``DJ1``...
are copied from the cleaned track rows, so they are exactly the track table's (and the graph's)
names and can be searched. A set with no cleaned track rows keeps the page's DJ text in ``DJ``.

Columns (docs/data_dictionary.md, "sets_table"):
    set_id, site, platform, platforms    key; platform read from, and every platform listing it
    set_url, short_url                   the set's 1001tracklists page and short link
    DJ, DJ0..DJn, dj_raw                 cleaned DJ names (as the track table), and as on the page
    title, date, event                   as on the page (date ISO ``YYYY-MM-DD``)
    duration_seconds, duration_raw       parsed from e.g. "58 minutes 6 seconds"
    genres, track_count                  the page's genre tags, "|"-joined; tracks listed
    youtube_id, youtube_url              one YouTube recording (the first the page lists)
    parser_version, fetched_at           provenance
"""

import re

import pandas as pd

from src.silver import write_silver_run
from src.silver_quality import _result

TABLE = "sets_table"
COLUMNS = (  # always present; DJ0..DJn follow DJ, as many as the track table has
    "set_id",
    "site",
    "platform",
    "platforms",
    "set_url",
    "short_url",
    "DJ",
    "dj_raw",
    "title",
    "date",
    "event",
    "duration_seconds",
    "duration_raw",
    "genres",
    "track_count",
    "youtube_id",
    "youtube_url",
    "parser_version",
    "fetched_at",
)
_DJ_SPLIT = re.compile(r"DJ\d+")
YOUTUBE_URL = re.compile(r"^https://www\.youtube\.com/watch\?v=[\w-]{11}$")
_DURATION_PART = re.compile(r"(\d+)\s*(hour|minute|second)s?", re.IGNORECASE)
_SECONDS = {"hour": 3600, "minute": 60, "second": 1}

ROW_DROP_CRITICAL = 0.50  # sets fell by more than half vs. the previous run: a scraper broke
ROW_CHANGE_WARN = 0.20
YOUTUBE_COVERAGE_WARN = 0.70  # 2026-12-26: 88% of sets have a YouTube link
TITLE_BLANK_WARN = 0.01  # 2026-12-26: 0%


def parse_duration(raw: object) -> int | None:
    """Seconds from the page's text ("1 hour 18 seconds", "58 minutes 6 seconds"); None if it
    has no hours, minutes or seconds in it."""
    if not isinstance(raw, str):
        return None
    parts = _DURATION_PART.findall(raw)
    if not parts:
        return None
    return sum(int(n) * _SECONDS[unit.lower()] for n, unit in parts)


def _blank_to_none(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _first_link(links: pd.DataFrame, link_type: str, url_pattern: re.Pattern | None = None):
    """set_id -> (media_id, url) of the first link of this type the page lists. Row order in
    bronze is page order, so "first" is stable for the same page."""
    rows = links[(links["link_type"] == link_type) & links["url"].notna()]
    if url_pattern is not None:
        rows = rows[rows["url"].str.match(url_pattern)]
    first = rows.drop_duplicates("set_id", keep="first").set_index("set_id")
    return first["media_id"], first["url"]


def _dj_columns(tracks: pd.DataFrame | None) -> list[str]:
    if tracks is None:
        return []
    return sorted((c for c in tracks.columns if _DJ_SPLIT.fullmatch(c)), key=lambda c: int(c[2:]))


def build_sets_table(
    sets: pd.DataFrame, links: pd.DataFrame, tracks: pd.DataFrame | None = None
) -> pd.DataFrame:
    """The silver sets table from the bronze current view's ``sets`` and ``set_links``, for the
    sets of the cleaned track rows ``tracks`` and with their DJ names (``DJ``, ``DJ0``...).
    Without ``tracks``, every set, with the page's DJ text. Deterministic: one row per
    ``set_id``, sorted by it."""
    platform = sets["platform"]
    out = pd.DataFrame(
        {
            "set_id": sets["set_id"],
            "site": sets["site"],
            "platform": platform,
            "platforms": sets["platforms"] if "platforms" in sets else platform,
            "set_url": sets["set_url"],
            "dj_raw": sets["dj_raw"].map(_blank_to_none),
            "title": sets["set_title_raw"].map(_blank_to_none),
            "date": pd.to_datetime(sets["set_date"]).dt.strftime("%Y-%m-%d"),
            "event": sets["event_raw"].map(_blank_to_none),
            "duration_seconds": sets["duration_raw"].map(parse_duration).astype("Int64"),
            "duration_raw": sets["duration_raw"].map(_blank_to_none),
            "genres": sets["genres_raw"].map(
                lambda g: "|".join(map(str, g)) if g is not None else ""
            ),
            "track_count": sets["track_count"].astype(int),
            "parser_version": sets["parser_version"],
            "fetched_at": sets["fetched_at"],
        }
    )
    out = out.drop_duplicates("set_id", keep="last").set_index("set_id")

    dj_cols = _dj_columns(tracks)
    if tracks is not None and "set_id" in tracks:
        # Exactly the sets of the track table (src.main reads one platform, the build-silver
        # job every platform), so the two tables always join one to one.
        out = out[out.index.isin(tracks["set_id"])]
        names = tracks.drop_duplicates("set_id").set_index("set_id")
        names = names[[c for c in ("DJ", *dj_cols) if c in names.columns]].reindex(out.index)
    else:
        names = pd.DataFrame(index=out.index)
    page_dj = out["dj_raw"].astype("object")
    out["DJ"] = names["DJ"].astype("object").fillna(page_dj) if "DJ" in names else page_dj
    for col in dj_cols:
        out[col] = names[col]

    yt_id, yt_url = _first_link(links, "youtube", YOUTUBE_URL)
    _, short_url = _first_link(links, "short_link")
    out["youtube_id"] = yt_id.reindex(out.index)
    out["youtube_url"] = yt_url.reindex(out.index)
    out["short_url"] = short_url.reindex(out.index)
    out = out.reset_index().sort_values("set_id", ignore_index=True)
    order = list(COLUMNS)
    order[order.index("DJ") + 1 : order.index("DJ") + 1] = dj_cols
    return out[order]


def write_sets_run(tracks: pd.DataFrame, inputs: list, *, storage=None, root=None):
    """Load the bronze sets, build the table for these cleaned ``tracks`` and write it as a silver
    run. Returns ``(run, written)``; raises ``QualityError`` on a critical check (nothing written).
    Call right after the track table's run, with the same bronze (``storage``) and lineage."""
    from src.utils.data_loading import PATHS, load_bronze_set_details

    table = build_sets_table(*load_bronze_set_details(storage=storage), tracks)
    return write_silver_run(
        table,
        inputs=inputs,
        root=PATHS.processed.dir if root is None else root,
        table=TABLE,
        quality_check=check_sets_quality,
    )


def check_sets_quality(df: pd.DataFrame, previous_rows: int | None = None) -> list[dict]:
    """Checks before a sets run is written (same severities as ``src/silver_quality.py``)."""
    missing = [c for c in COLUMNS if c not in df.columns]
    results = [_result("required_columns", "critical", not missing, missing)]
    if missing:
        return results

    dups = int(df["set_id"].duplicated().sum())
    results.append(_result("unique_set_id", "critical", dups == 0, dups, 0))
    no_url = int(df["set_url"].isna().sum())
    results.append(_result("set_url_not_null", "critical", no_url == 0, no_url, 0))
    # DJ is how the table is searched and joined to the track table (with date).
    no_dj = int(df["DJ"].isna().sum())
    results.append(_result("dj_not_null", "critical", no_dj == 0, no_dj, 0))
    no_platform = int(df["platform"].isna().sum())
    results.append(_result("platform_not_null", "critical", no_platform == 0, no_platform, 0))

    if previous_rows:
        change = (len(df) - previous_rows) / previous_rows
        results.append(
            _result(
                "row_drop",
                "critical",
                change >= -ROW_DROP_CRITICAL,
                round(change, 3),
                -ROW_DROP_CRITICAL,
            )
        )
        results.append(
            _result(
                "row_change",
                "warn",
                abs(change) <= ROW_CHANGE_WARN,
                round(change, 3),
                ROW_CHANGE_WARN,
            )
        )

    n = max(len(df), 1)
    youtube = round(float(df["youtube_url"].notna().sum()) / n, 3)
    results.append(
        _result(
            "youtube_coverage",
            "warn",
            youtube >= YOUTUBE_COVERAGE_WARN,
            youtube,
            YOUTUBE_COVERAGE_WARN,
        )
    )
    blank = round(float(df["title"].isna().sum()) / n, 3)
    results.append(
        _result("title_blank", "warn", blank <= TITLE_BLANK_WARN, blank, TITLE_BLANK_WARN)
    )
    return results
