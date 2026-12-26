"""The ``plan`` step: which sets to fetch, re-fetch or skip (docs/web_scraper_design.md,
"Recheck rules").

Pure: the inputs are the listing (``IndexEntry``) and what bronze already holds
(``StoredSet``, derived from every committed ``sets`` row by ``stored_sets``); the clock is a
parameter. The scraper keeps no other state.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd

from src.scrapers.models import IndexEntry, SetIndexRow, SetRef

RECENT_DAYS = 30  # sets younger than this are re-fetched weekly
RECENT_REFETCH = timedelta(days=7)
YOUNG_DAYS = 365  # open IDs, younger than 1 year: every 30 days
YOUNG_REFETCH = timedelta(days=30)
OLD_DAYS = 3 * 365  # open IDs, 1-3 years: every 180 days; older: frozen
OLD_REFETCH = timedelta(days=180)
UNCHANGED_LIMIT = 3  # this many re-fetches in a row with no change: frozen
DEFAULT_MAX_FETCHES = 150

# Lower runs first when the per-run cap bites.
_PRIORITY = {
    "forced": 0,
    "new": 1,
    "listing_changed": 2,
    "cache_lossy": 3,
    "recent": 4,
    "open_ids_30d": 5,
    "open_ids_180d": 6,
}


@dataclass(frozen=True)
class StoredSet:
    """What bronze knows about one set (its newest parse plus its fetch history)."""

    ref: SetRef
    set_date: date | None
    last_fetched_at: datetime
    track_count: int
    ided_count: int | None  # the page's own "IDed" figure
    open_ids: int  # full_id + partial_id tracks
    unchanged_refetches: int  # trailing re-fetches whose tracklist_hash didn't change
    cache_lossy: bool  # newest parse came from the legacy cp1252 cache and lost characters


@dataclass(frozen=True)
class Decision:
    ref: SetRef
    action: str  # fetch, refetch, skip
    reason: str
    entry: IndexEntry | None = None
    last_fetched_at: datetime | None = None

    @property
    def to_fetch(self) -> bool:
        return self.action in ("fetch", "refetch")

    def index_row(self, discovered_at: datetime) -> SetIndexRow:
        e = self.entry
        return SetIndexRow(
            set_id=self.ref.set_id,
            site=self.ref.site,
            platform=self.ref.platform,
            site_set_id=self.ref.site_set_id,
            set_url=self.ref.set_url,
            set_title=e.set_title if e else None,
            listing_set_date=e.listing_set_date if e else None,
            listing_ided_count=e.listing_ided_count if e else None,
            listing_track_count=e.listing_track_count if e else None,
            discovered_at=discovered_at if e else None,
            action=self.action,
            reason=self.reason,
        )


def _listing_changed(entry: IndexEntry | None, stored: StoredSet) -> bool:
    if entry is None or entry.listing_track_count is None:
        return False
    stored_ided = (
        stored.ided_count if stored.ided_count is not None else stored.track_count - stored.open_ids
    )
    return (entry.listing_ided_count, entry.listing_track_count) != (
        stored_ided,
        stored.track_count,
    )


def decide(stored: StoredSet, entry: IndexEntry | None, now: datetime) -> tuple[str, str]:
    """(action, reason) for a set already in bronze."""
    since = now - stored.last_fetched_at
    if _listing_changed(entry, stored):
        return "refetch", "listing_changed"
    if stored.cache_lossy:
        return "refetch", "cache_lossy"
    set_date = stored.set_date or (entry.listing_set_date if entry else None)
    age_days = (now.date() - set_date).days if set_date else None
    if age_days is not None and age_days < RECENT_DAYS:
        return ("refetch", "recent") if since >= RECENT_REFETCH else ("skip", "recent_wait")
    if stored.open_ids == 0:
        return "skip", "complete"
    if stored.unchanged_refetches >= UNCHANGED_LIMIT or age_days is None or age_days > OLD_DAYS:
        return "skip", "frozen"
    if age_days < YOUNG_DAYS:
        return ("refetch", "open_ids_30d") if since >= YOUNG_REFETCH else ("skip", "open_ids_wait")
    return ("refetch", "open_ids_180d") if since >= OLD_REFETCH else ("skip", "open_ids_wait")


def plan(
    entries: list[IndexEntry],
    stored: dict[str, StoredSet],
    now: datetime,
    *,
    force: frozenset[str] = frozenset(),
    max_fetches: int = DEFAULT_MAX_FETCHES,
) -> list[Decision]:
    """One decision per set in the listing or in bronze. Over the cap, the lowest-priority
    fetches become ``skip`` with reason ``over_cap`` (they come up again next run)."""
    by_id = {e.set_id: e for e in entries}
    decisions = []
    for set_id in sorted(by_id.keys() | stored.keys()):
        entry, known = by_id.get(set_id), stored.get(set_id)
        ref = entry.ref() if entry else known.ref
        last = known.last_fetched_at if known else None
        if set_id in force:
            action, reason = ("refetch" if known else "fetch"), "forced"
        elif known is None:
            action, reason = "fetch", "new"
        else:
            action, reason = decide(known, entry, now)
        decisions.append(Decision(ref, action, reason, entry, last))

    wanted = sorted(
        (d for d in decisions if d.to_fetch),
        key=lambda d: (
            _PRIORITY.get(d.reason, 9),
            d.last_fetched_at.timestamp() if d.last_fetched_at else float("-inf"),
            # newest set first (backfills recent years before 2010)
            -(d.entry.listing_set_date.toordinal()) if d.entry and d.entry.listing_set_date else 0,
            d.ref.set_id,
        ),
    )
    allowed = {d.ref.set_id for d in wanted[:max_fetches]}
    return [
        d
        if not d.to_fetch or d.ref.set_id in allowed
        else Decision(d.ref, "skip", "over_cap", d.entry, d.last_fetched_at)
        for d in decisions
    ]


def stored_sets(all_sets: pd.DataFrame, current: pd.DataFrame) -> dict[str, StoredSet]:
    """``StoredSet`` per set from every committed ``sets`` row (history) and the current view."""
    if current.empty:
        return {}
    history = (
        all_sets.sort_values(["fetched_at", "parser_version", "run_id"])
        .drop_duplicates(["set_id", "fetched_at"], keep="last")  # reparses aren't re-fetches
        .groupby("set_id")["tracklist_hash"]
        .apply(list)
    )
    result = {}
    for row in current.itertuples(index=False):
        hashes = history.get(row.set_id, [])
        unchanged = 0
        for prev, cur in zip(reversed(hashes[:-1]), reversed(hashes[1:]), strict=True):
            if prev != cur:
                break
            unchanged += 1
        result[row.set_id] = StoredSet(
            ref=SetRef(row.site, row.platform, row.site_set_id, row.set_url),
            set_date=row.set_date if pd.notna(row.set_date) else None,
            last_fetched_at=pd.Timestamp(row.fetched_at).to_pydatetime(),
            track_count=int(row.track_count),
            ided_count=None if pd.isna(row.ided_count) else int(row.ided_count),
            open_ids=int(row.full_id_count) + int(row.partial_id_count),
            unchanged_refetches=unchanged,
            cache_lossy="cache_encoding_lossy" in list(row.parse_warnings),
        )
    return result
