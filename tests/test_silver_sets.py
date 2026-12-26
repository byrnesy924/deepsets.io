from datetime import UTC, date, datetime

import pandas as pd
import pytest

from src import silver
from src import silver_sets as ss
from src.silver_quality import has_critical_failure


def _set(set_id, **over):
    row = {
        "set_id": set_id,
        "site": "1001tracklists",
        "platform": "BoilerRoom",
        "set_url": f"https://www.1001tracklists.com/tracklist/{set_id}/x.html",
        "set_title_raw": f"DJ {set_id} @ Boiler Room London 2024-01-20",
        "dj_raw": f"DJ {set_id}",
        "set_date": date(2024, 1, 20),
        "event_raw": "London",
        "genres_raw": ["House", "Techno"],
        "duration_raw": "58 minutes 6 seconds",
        "track_count": 13,
        "parser_version": "1001tracklists@4",
        "fetched_at": datetime(2026, 12, 26, tzinfo=UTC),
    }
    return {**row, **over}


def _link(set_id, link_type, media_id, url):
    return {"set_id": set_id, "link_type": link_type, "media_id": media_id, "url": url}


@pytest.fixture
def bronze():
    sets = pd.DataFrame(
        [
            _set("b2"),
            _set("a1", set_title_raw="  ", event_raw=None, duration_raw=None, set_date=None),
        ]
    )
    links = pd.DataFrame(
        [
            _link("b2", "short_link", None, "https://1001.tl/b2"),
            _link("b2", "soundcloud", "1", "https://api.soundcloud.com/tracks/1"),
            _link("b2", "youtube", "AAAAAAAAAAA", "https://www.youtube.com/watch?v=AAAAAAAAAAA"),
            _link("b2", "youtube", "BBBBBBBBBBB", "https://www.youtube.com/watch?v=BBBBBBBBBBB"),
            _link("a1", "youtube", "bad", "https://example.com/not-youtube"),
        ]
    )
    return sets, links


@pytest.fixture
def tracks():
    """Cleaned track rows: the names differ from the page on purpose (cleaning fixed them)."""
    return pd.DataFrame(
        {
            "set_id": ["b2", "b2", "a1"],
            "DJ": ["Skream & Benga", "Skream & Benga", "Ben UFO"],
            "DJ0": ["Skream", "Skream", "Ben UFO"],
            "DJ1": ["Benga", "Benga", None],
            "Number": [1, 2, 1],
        }
    )


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [
        ("58 minutes 6 seconds", 3486),
        ("1 hour 18 seconds", 3618),
        ("2 hours", 7200),
        ("1 hour 1 minute 1 second", 3661),
        ("", None),
        (None, None),
        ("soon", None),
    ],
)
def test_parse_duration(raw, seconds):
    assert ss.parse_duration(raw) == seconds


def test_one_row_per_set_sorted_with_first_valid_youtube_link(bronze):
    table = ss.build_sets_table(*bronze)
    assert list(table.columns) == list(ss.COLUMNS)  # no track table: no DJ0..DJn
    assert table["set_id"].tolist() == ["a1", "b2"]
    b2 = table.set_index("set_id").loc["b2"]
    assert b2["youtube_url"] == "https://www.youtube.com/watch?v=AAAAAAAAAAA"  # first listed
    assert (b2["youtube_id"], b2["short_url"]) == ("AAAAAAAAAAA", "https://1001.tl/b2")
    assert (b2["date"], b2["duration_seconds"], b2["genres"]) == (
        "2024-01-20",
        3486,
        "House|Techno",
    )


def test_blank_and_missing_fields_become_null(bronze):
    a1 = ss.build_sets_table(*bronze).set_index("set_id").loc["a1"]
    assert pd.isna(a1["title"])
    assert pd.isna(a1["event"])
    assert pd.isna(a1["duration_seconds"])
    assert pd.isna(a1["youtube_url"])  # a non-YouTube URL under link_type youtube is ignored
    assert pd.isna(a1["date"])


def test_dj_names_come_from_the_track_table(bronze, tracks):
    table = ss.build_sets_table(*bronze, tracks).set_index("set_id")
    cols = list(table.reset_index().columns)
    assert cols[cols.index("DJ") : cols.index("DJ") + 3] == ["DJ", "DJ0", "DJ1"]
    assert table.loc["b2", ["DJ", "DJ0", "DJ1", "dj_raw"]].tolist() == [
        "Skream & Benga",
        "Skream",
        "Benga",
        "DJ b2",
    ]
    assert (table.loc["a1", "platform"], table.loc["a1", "platforms"]) == ("BoilerRoom",) * 2


def test_only_the_sets_of_the_track_table(bronze, tracks):
    table = ss.build_sets_table(*bronze, tracks[tracks["set_id"] == "b2"])
    assert table["set_id"].tolist() == ["b2"]


def test_without_track_rows_dj_is_the_page_text(bronze):
    table = ss.build_sets_table(*bronze).set_index("set_id")
    assert table.loc["b2", "DJ"] == "DJ b2"


def test_quality_blocks_duplicate_sets_and_big_drops(bronze):
    table = ss.build_sets_table(*bronze)
    assert not has_critical_failure(ss.check_sets_quality(table, previous_rows=2))
    assert has_critical_failure(ss.check_sets_quality(pd.concat([table, table]), None))
    assert has_critical_failure(ss.check_sets_quality(table, previous_rows=10))
    assert has_critical_failure(ss.check_sets_quality(table.assign(DJ=None), None))
    assert has_critical_failure(ss.check_sets_quality(table.assign(platform=None), None))


def test_written_as_its_own_silver_table(tmp_path, bronze):
    table = ss.build_sets_table(*bronze)
    run, written = silver.write_silver_run(
        table, inputs=[], root=tmp_path, table=ss.TABLE, quality_check=ss.check_sets_quality
    )
    assert written and run.path.parent == tmp_path / "silver" / ss.TABLE
    assert run.manifest["table"] == ss.TABLE
    assert silver.latest_silver_run(tmp_path, ss.TABLE).run_id == run.run_id
    assert silver.latest_silver_run(tmp_path) is None  # the track table is untouched
    pd.testing.assert_frame_equal(pd.read_parquet(run.data_path), table, check_dtype=False)


def test_write_sets_run_reads_bronze_like_the_track_table(tmp_path, monkeypatch, bronze, tracks):
    seen = {}

    def fake_details(storage=None):
        seen["storage"] = storage
        return bronze

    monkeypatch.setattr("src.utils.data_loading.load_bronze_set_details", fake_details)
    run, written = ss.write_sets_run(tracks, ["m.json"], storage="s3", root=tmp_path)
    assert written and seen["storage"] == "s3"
    assert run.path.parent == tmp_path / "silver" / "sets_table"
    assert run.manifest["inputs"] == [{"uri": "m.json"}]
    assert pd.read_parquet(run.data_path)["DJ"].tolist() == ["Ben UFO", "Skream & Benga"]
