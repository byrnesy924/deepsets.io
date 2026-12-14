"""Fetch timeline of a run from its work files (src/scrapers/fetch_timeline.py)."""

import json
from datetime import UTC, datetime, timedelta

from src.scrapers.bronze_store import RunRef
from src.scrapers.fetch_timeline import load_fetch_rows, report, segments
from src.storage import LocalStorage


def test_blocks_of_failures_show_as_segments(tmp_path):
    storage = LocalStorage(tmp_path)
    run = RunRef("1001tracklists", "BoilerRoom", "20261208T230651Z")
    start = datetime(2026, 12, 8, 23, tzinfo=UTC)
    pattern = [("ok", 200)] * 3 + [("error", 401)] * 2 + [("ok", 200)]
    for n, (outcome, status) in enumerate(pattern):
        row = {
            "set_id": f"1001tracklists:s{n}",
            "outcome": outcome,
            "http_status": status,
            "fetched_at": (start + timedelta(seconds=11 * n)).isoformat(),
        }
        data = json.dumps(row).encode()
        storage.put(run.key(f"_work/fetch/{n:05d}.json"), data, content_type="application/json")
    df = load_fetch_rows(storage, run)
    seg = segments(df)
    assert list(seg["pages"]) == [3, 2, 1] and list(seg["status"]) == [200, 401, 200]
    assert "first non-ok: page 4" in report(df)
