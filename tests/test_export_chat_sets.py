import io
import json
from datetime import UTC, date, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.chat.sets import LATEST_KEY, SetLists
from src.export_chat_sets import build_payload, publish
from src.storage import LocalStorage


def _set(set_id, fetched, title="Set", djs=("Skream",), day=date(2020, 1, 1), parser="1"):
    return {
        "set_id": set_id, "site": set_id.split(":")[0], "platform": "?",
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
    return Bronze(tmp_path / "raw")


def _by_id(payload):
    return {s["set_id"]: s for s in payload["sets"]}


def test_newest_fetch_wins_and_its_tracks_come_with_it(bronze):
    s = "1001tracklists:a"
    bronze.run("1001tracklists", "BoilerRoom", "r1", [_set(s, 1, "Old")], [_track(s, 1, "Old")])
    tracks = [_track(s, 2, "Second"), _track(s, 1, "First")]
    bronze.run("1001tracklists", "BoilerRoom", "r2", [_set(s, 2, "New")], tracks)
    got = _by_id(build_payload(bronze.storage))[s]
    assert got["title"] == "New"
    assert [t["title"] for t in got["tracks"]] == ["First", "Second"]


def test_a_set_on_two_platforms_is_kept_once_with_both(bronze):
    s = "ryser:b"
    bronze.run("ryser", "Awakenings", "r1", [_set(s, 1)], [_track(s, 1, "T")])
    bronze.run("ryser", "ADE", "r1", [_set(s, 1)], [_track(s, 1, "T")])
    got = _by_id(build_payload(bronze.storage))[s]
    assert got["platforms"] == ["ADE", "Awakenings"]
    assert len(got["tracks"]) == 1


def test_uncommitted_runs_are_ignored_and_links_are_read(bronze):
    s = "1001tracklists:c"
    link = {"set_id": s, "link_type": "youtube", "media_id": "v", "url": None}
    bronze.run("1001tracklists", "BoilerRoom", "r1", [_set(s, 1)], links=[link])
    bronze.run("1001tracklists", "BoilerRoom", "r2", [_set(s, 5, "Aborted")], commit=False)
    got = _by_id(build_payload(bronze.storage))[s]
    assert got["title"] == "Set"
    assert got["links"][0]["media_id"] == "v"


def test_no_runs_is_an_error(bronze):
    with pytest.raises(FileNotFoundError):
        build_payload(bronze.storage)


def test_publish_is_content_addressed_and_the_chat_can_read_it(bronze, tmp_path):
    s = "1001tracklists:a"
    bronze.run("1001tracklists", "BoilerRoom", "r1", [_set(s, 1)], [_track(s, 1, "T")])
    gold = LocalStorage(tmp_path / "processed")
    payload = build_payload(bronze.storage)
    version, written = publish(payload, gold)
    assert written
    assert publish(build_payload(bronze.storage), gold) == (version, False)  # same bronze

    pointer = json.loads(gold.get(LATEST_KEY))
    assert pointer["version"] == version
    import gzip

    read = SetLists.from_payload(version, json.loads(gzip.decompress(gold.get(pointer["key"]))))
    assert read.sets[s].set_date == date(2020, 1, 1)
    assert read.tracklist(s)[0].title == "T"
