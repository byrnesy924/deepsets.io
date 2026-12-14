import gzip
import json
from datetime import date

import pandas as pd

from src.chat.sets import LATEST_KEY, SetLists
from src.export_chat_sets import build_payload, publish
from src.storage import LocalStorage
from src.web_plays import _play_records


def _row(dj, day, number, track, artists, remixers=(), genre="Dubstep", **extra):
    row = {"DJ": dj, "Date": day, "Number": number, "TrackName": track, "Genre": genre}
    row.update({f"DJ{i}": n for i, n in enumerate(dj.split(" & "))})
    row.update({f"Artist{i}": a for i, a in enumerate(artists)})
    row.update({f"RemixOrEdit{i}": r for i, r in enumerate(remixers)})
    return row | extra


LEGACY = pd.DataFrame(
    [
        _row("Skream & Benga", "2020-01-01", 2, "Second", ["Mala"]),
        _row("Skream & Benga", "2020-01-01", 1, "First", ["Mala", "Coki"], ["Coki"]),
        _row("Skream", "2015-05-05", 1, None, [], genre=None),  # an unidentified track
    ]
)


def _by_id(payload):
    return {s["set_id"]: s for s in payload["sets"]}


def test_legacy_silver_gives_one_set_per_dj_and_date_in_running_order():
    payload = build_payload(LEGACY, "run1")
    assert payload["silverRunId"] == "run1"
    sets = _by_id(payload)
    assert set(sets) == {"legacy:2020-01-01:Skream & Benga", "legacy:2015-05-05:Skream"}
    pair = sets["legacy:2020-01-01:Skream & Benga"]
    assert pair["dj_names"] == ["Skream", "Benga"]  # the graph's node ids
    assert [t["title"] for t in pair["tracks"]] == ["First", "Second"]
    assert pair["tracks"][0]["artist"] == "Mala & Coki"
    assert pair["tracks"][0]["remixers"] == ["Coki"]
    assert pair["set_url"] is None and pair["platforms"] == []
    unknown = sets["legacy:2015-05-05:Skream"]["tracks"][0]
    assert (unknown["title"], unknown["artist"], unknown["genre"]) == ("ID", "ID", None)


def test_tracks_match_the_plays_behind_the_graph_edges():
    payload = build_payload(LEGACY, "run1")
    ours = sorted((t["title"], t["artist"]) for s in payload["sets"] for t in s["tracks"])
    plays = sorted((p["track"], p["artist"]) for p in _play_records(LEGACY))
    assert ours == plays
    assert sum(s["track_count"] for s in payload["sets"]) == len(LEGACY)


def test_silver_from_bronze_uses_set_ids_and_carries_bronze_columns():
    bronze = pd.DataFrame(
        [
            _row("Skream", "2020-01-01", 1, "T", ["A"], set_id="1001tracklists:a",
                 set_url="https://example.test/a", site="1001tracklists",
                 platforms="BoilerRoom|ADE", track_url="https://example.test/t", label_raw="L"),
            _row("Skream", "2020-01-01", 1, "U", ["B"], set_id="1001tracklists:b"),
        ]
    )  # fmt: skip
    sets = _by_id(build_payload(bronze, "run2"))
    assert set(sets) == {"1001tracklists:a", "1001tracklists:b"}  # same DJ and day, two sets
    a = sets["1001tracklists:a"]
    assert a["set_url"] == "https://example.test/a"
    assert a["platforms"] == ["ADE", "BoilerRoom"]
    assert a["tracks"][0]["label"] == "L"


def test_publish_is_content_addressed_and_the_chat_can_read_it(tmp_path):
    gold = LocalStorage(tmp_path)
    version, written = publish(build_payload(LEGACY, "run1"), gold)
    assert written
    assert publish(build_payload(LEGACY, "run1"), gold) == (version, False)  # same silver

    pointer = json.loads(gold.get(LATEST_KEY))
    read = SetLists.from_payload(version, json.loads(gzip.decompress(gold.get(pointer["key"]))))
    assert read.silver_run_id == "run1"
    assert read.sets["legacy:2020-01-01:Skream & Benga"].set_date == date(2020, 1, 1)
    assert [s.set_id for s in read.sets_for_dj("skream")] == [
        "legacy:2020-01-01:Skream & Benga",
        "legacy:2015-05-05:Skream",
    ]
