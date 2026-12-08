"""Recheck rules (src/scrapers/recheck.py): which sets are fetched, re-fetched or skipped."""

from datetime import UTC, date, datetime, timedelta

import pytest

from src.scrapers.models import IndexEntry, SetRef
from src.scrapers.recheck import StoredSet, plan

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)


def _ref(i: str) -> SetRef:
    return SetRef("1001tracklists", "BoilerRoom", i, f"https://x/tracklist/{i}/s.html")


def _entry(i: str, ided=10, total=10, set_date=date(2025, 1, 1)) -> IndexEntry:
    ref = _ref(i)
    return IndexEntry(
        ref.site, ref.platform, i, ref.set_url, f"Set {i}", set_date, ided, total, True, False
    )


def _stored(
    i: str, *, age_days=400, fetched_days_ago=40, open_ids=0, total=10, unchanged=0, lossy=False
) -> StoredSet:
    return StoredSet(
        ref=_ref(i),
        set_date=(NOW - timedelta(days=age_days)).date(),
        last_fetched_at=NOW - timedelta(days=fetched_days_ago),
        track_count=total,
        ided_count=total - open_ids,
        open_ids=open_ids,
        unchanged_refetches=unchanged,
        cache_lossy=lossy,
    )


def _one(stored: StoredSet, entry: IndexEntry | None = None):
    (d,) = plan([entry] if entry else [], {stored.ref.set_id: stored}, NOW)
    return d.action, d.reason


def test_new_set_is_fetched():
    (d,) = plan([_entry("new")], {}, NOW)
    assert (d.action, d.reason, d.entry.set_title) == ("fetch", "new", "Set new")


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"age_days": 10, "fetched_days_ago": 8}, ("refetch", "recent")),
        ({"age_days": 10, "fetched_days_ago": 3}, ("skip", "recent_wait")),
        ({"open_ids": 0}, ("skip", "complete")),
        ({"age_days": 200, "fetched_days_ago": 31, "open_ids": 2}, ("refetch", "open_ids_30d")),
        ({"age_days": 200, "fetched_days_ago": 10, "open_ids": 2}, ("skip", "open_ids_wait")),
        ({"age_days": 700, "fetched_days_ago": 181, "open_ids": 2}, ("refetch", "open_ids_180d")),
        ({"age_days": 700, "fetched_days_ago": 100, "open_ids": 2}, ("skip", "open_ids_wait")),
        ({"age_days": 1200, "fetched_days_ago": 999, "open_ids": 2}, ("skip", "frozen")),
        (
            {"age_days": 200, "fetched_days_ago": 60, "open_ids": 2, "unchanged": 3},
            ("skip", "frozen"),
        ),
        ({"lossy": True}, ("refetch", "cache_lossy")),
    ],
)
def test_rules_for_stored_sets(kwargs, expected):
    assert _one(_stored("a", **kwargs)) == expected


def test_listing_change_refetches_even_old_complete_sets():
    stored = _stored("a", age_days=2000, fetched_days_ago=1, open_ids=0)
    assert _one(stored, _entry("a", ided=9, total=11)) == ("refetch", "listing_changed")
    assert _one(stored, _entry("a", ided=10, total=10)) == ("skip", "complete")


def test_cap_takes_newest_new_sets_first():
    entries = [_entry("old", set_date=date(2012, 1, 1)), _entry("new", set_date=date(2026, 1, 1))]
    decisions = plan(entries, {}, NOW, max_fetches=1)
    assert [d.ref.site_set_id for d in decisions if d.to_fetch] == ["new"]


def test_force_and_cap():
    stored = {s.ref.set_id: s for s in [_stored("old", open_ids=0)]}
    entries = [_entry(f"n{i}") for i in range(3)] + [_entry("old")]
    decisions = plan(entries, stored, NOW, force=frozenset({"1001tracklists:old"}), max_fetches=2)
    by_id = {d.ref.site_set_id: (d.action, d.reason) for d in decisions}
    assert by_id["old"] == ("refetch", "forced")  # forced comes first
    assert sum(d.to_fetch for d in decisions) == 2
    assert sorted(r for _, r in by_id.values()).count("over_cap") == 2
