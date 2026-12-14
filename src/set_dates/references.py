"""Bronze and legacy frames -> ``SetInfo`` for the matcher. Pure (frames in, objects out).

- **Targets:** undated sets from one site's bronze current view (Brizm, ryser.id).
- **References:** dated sets on the same platform: the 1001tracklists bronze current view
  (with YouTube ids and DJ links) and the legacy 1001tracklists CSV (DJ, date and tracks, no
  ids). A legacy set that is also in bronze (same DJ and date) is dropped in favour of bronze.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from src.set_dates.match import SetInfo, make_set_info, norm

LEGACY_SITE = "1001tracklists-legacy"


def _date(value) -> date | None:
    if value is None or (not isinstance(value, list | tuple) and pd.isna(value)):
        return None
    return pd.Timestamp(value).date()


def _list(value) -> list:
    return [] if value is None or isinstance(value, float) else list(value)


def bronze_sets(
    view: dict[str, pd.DataFrame],
    *,
    extra_text: dict[str, list[str]] | None = None,
) -> list[SetInfo]:
    """``SetInfo`` per set in a bronze current view (``BronzeStore.current_view``).
    ``extra_text``: more text to search for DJ names, by set id (e.g. YouTube titles)."""
    sets, links, tracks = view["sets"], view["set_links"], view["tracklists"]
    if sets.empty:
        return []
    videos = (
        links[links["link_type"] == "youtube"].groupby("set_id")["media_id"].apply(list).to_dict()
    )
    texts = tracks.groupby("set_id")["track_text_raw"].apply(list).to_dict()
    out = []
    for row in sets.itertuples(index=False):
        out.append(
            make_set_info(
                set_id=row.set_id,
                site=row.site,
                platform=row.platform,
                texts=[row.set_title_raw, row.dj_raw, row.event_raw]
                + (extra_text or {}).get(row.set_id, []),
                dj=row.dj_raw,
                dj_names=_list(row.dj_names),
                set_date=_date(row.set_date),
                video_ids=videos.get(row.set_id, []),
                tracks=texts.get(row.set_id, []),
                event=row.event_raw,
            )
        )
    return out


def legacy_sets(df: pd.DataFrame, platform: str = "BoilerRoom") -> list[SetInfo]:
    """``SetInfo`` per (DJ, Date) set in the legacy 1001tracklists CSV (``TrackName`` is the
    "Artist - Title" text)."""
    out = []
    for (dj, day), group in df.groupby(["DJ", "Date"], sort=True):
        out.append(
            make_set_info(
                set_id=f"{LEGACY_SITE}:{dj}|{day}",
                site=LEGACY_SITE,
                platform=platform,
                texts=[dj],
                dj=dj,
                set_date=_date(day),
                tracks=group["TrackName"].tolist(),
            )
        )
    return out


def merge_references(bronze: list[SetInfo], legacy: list[SetInfo]) -> list[SetInfo]:
    """Bronze references plus the legacy sets bronze doesn't already hold (same DJ and date)."""
    held = {(norm(r.dj_raw), r.set_date) for r in bronze}
    return bronze + [r for r in legacy if (norm(r.dj_raw), r.set_date) not in held]
