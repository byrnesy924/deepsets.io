import io
import json
from datetime import UTC, date, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.chat.sets import SetListsLoader, load_set_lists
from src.storage import LocalStorage


def _set(set_id, fetched, title="Set", djs=("Skream",), day=date(2020, 1, 1), parser="1"):
    return {
        "set_id": set_id, "site": set_id.split(":")[0], "platform": "?", "site_set_id": "x",
        "set_url": f"https://example.test/{set_id}", "set_title_raw": title,
        "dj_names": list(djs), "set_date": day, "event_raw": None, "genres_raw": ["Dubstep"],
        "duration_raw": None, "track_count": 2, "ided_count": 1,
        "fetched_at": datetime(2026, 1, fetched, tzinfo=UTC), "parser_version": parser,
    }  # fmt: skip


def _track(set_id, position, title):
    return {
        "set_id": set_id, "track_position": position, "is_played_with": False,
        "cue_seconds": None, "track_text_raw": f"A - {title}", "name_raw": title,
        "artist_raw": "A", "label_raw": None, "artist_names": ["A"], "artist_roles": ["artist"],
        "remix_type_raw": None, "id_status": "full_id", "track_url": None,
    }  # fmt: skip


class Bronze:
    def __init__(self, root):
        self.storage = LocalStorage(root)

    def run(self, site, platform, run_id, sets, tracks=(), links=(), commit=True):
        prefix = f"bronze/runs/site={site}/platform={platform}/run={run_id}/"
        for name, rows in (("sets", sets), ("tracklists", tracks), ("set_links", links)):
            rows = [dict(r, platform=platform) if name == "sets" else r for r in rows]
            buffer = io.BytesIO()
            pq.write_table(pa.Table.from_pylist(rows), buffer)
            self.storage.put(f"{prefix}{name}.parquet", buffer.getvalue(), content_type="x")
        if commit:
            self.storage.put(f"{prefix}_manifest.json", json.dumps({}).encode(), content_type="x")


@pytest.fixture
def bronze(tmp_path):
    return Bronze(tmp_path)


def test_newest_fetch_wins_and_its_tracks_come_with_it(bronze):
    s = "1001tracklists:a"
    bronze.run("1001tracklists", "BoilerRoom", "r1", [_set(s, 1, "Old")], [_track(s, 1, "Old")])
    bronze.run("1001tracklists", "BoilerRoom", "r2", [_set(s, 2, "New")],
               [_track(s, 2, "Second"), _track(s, 1, "First")])  # fmt: skip
    data = load_set_lists(bronze.storage)
    assert data.sets[s].title == "New"
    assert [t.title for t in data.tracklist(s)] == ["First", "Second"]


def test_a_set_on_two_platforms_is_kept_once_with_both(bronze):
    s = "ryser:b"
    bronze.run("ryser", "Awakenings", "r1", [_set(s, 1)], [_track(s, 1, "T")])
    bronze.run("ryser", "ADE", "r1", [_set(s, 1)], [_track(s, 1, "T")])
    data = load_set_lists(bronze.storage)
    assert data.sets[s].platforms == ("ADE", "Awakenings")
    assert len(data.tracklist(s)) == 1


def test_uncommitted_runs_are_ignored_and_links_are_read(bronze):
    s = "1001tracklists:c"
    link = {"set_id": s, "link_type": "youtube", "media_id": "v", "url": None}
    bronze.run("1001tracklists", "BoilerRoom", "r1", [_set(s, 1)], links=[link])
    bronze.run("1001tracklists", "BoilerRoom", "r2", [_set(s, 5, "Aborted")], commit=False)
    data = load_set_lists(bronze.storage)
    assert data.sets[s].title == "Set"
    assert data.sets[s].links[0].media_id == "v"


def test_sets_for_dj_is_case_insensitive_and_newest_first(bronze):
    old, new = "1001tracklists:o", "1001tracklists:n"
    rows = [_set(old, 1, day=date(2015, 1, 1)), _set(new, 1, djs=("SKREAM", "Benga"))]
    bronze.run("1001tracklists", "BoilerRoom", "r1", rows)
    data = load_set_lists(bronze.storage)
    assert [s.set_id for s in data.sets_for_dj("skream")] == [new, old]


def test_no_runs_is_an_error(bronze):
    with pytest.raises(FileNotFoundError):
        load_set_lists(bronze.storage)


def test_loader_reloads_only_after_a_new_run_and_keeps_old_data_on_failure(bronze):
    s = "1001tracklists:a"
    bronze.run("1001tracklists", "BoilerRoom", "r1", [_set(s, 1, "One")])
    now = [0.0]
    loader = SetListsLoader(bronze.storage, ttl=60, clock=lambda: now[0])
    first = loader.get()
    now[0] = 61
    assert loader.get() is first  # nothing new committed
    bronze.run("1001tracklists", "BoilerRoom", "r2", [_set(s, 2, "Two")])
    assert loader.get() is first  # still within the TTL
    now[0] = 122
    assert loader.get().sets[s].title == "Two"

    loader._storage = None  # every read now fails
    now[0] = 200
    assert loader.get().sets[s].title == "Two"
