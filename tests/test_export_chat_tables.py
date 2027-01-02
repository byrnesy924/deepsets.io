"""Chat gold tables (src/export_chat_tables.py), read back by the chat (src/chat/sets.py) and
searched by its tools (src/chat/agent_tools.py)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd
import pytest

from src import export_chat_tables as ect
from src import silver
from src.chat.agent_tools import AgentTools
from src.chat.sets import SetListsLoader
from src.enrichment import genre_tables as gt
from src.storage import LocalStorage
from tests.chat_helpers import sample_graph

TRACK_INPUT = "data/processed/silver/cleaned_boiler_room_data/run=R1/_manifest.json"


@pytest.fixture
def silver_root(tmp_path):
    tracks = pd.DataFrame(
        {
            "set_id": ["s1", "s1", "s1", "s2"],
            "DJ": ["Skream", "Skream", "Skream", "Mala"],
            "DJ0": ["Skream", "Skream", "Skream", "Mala"],
            "Date": ["2020-01-01", "2020-01-01", "2020-01-01", "2021-05-05"],
            "Number": [2, 1, 3, 1],
            "TrackName": ["Anti War Dub", "Midnight", "Gone", "Midnight"],
            "Artist": ["Digital Mystikz", "Skream", "Mala", "Skream"],
            "Genre": ["Dubstep", None, None, "Dub"],
            "Artist0": ["Digital Mystikz", "Skream", "Mala", "Skream"],
            "RemixOrEdit0": [None, None, None, None],
        }
    )
    sets = pd.DataFrame(
        {
            "set_id": ["s1", "s2"],
            "DJ": ["Skream", "Mala"],
            "DJ0": ["Skream", "Mala"],
            "date": ["2020-01-01", "2021-05-05"],
            "title": ["Skream Boiler Room London", "Mala Boiler Room"],
            "genres": ["Dubstep|Grime", ""],
            "track_count": [3, 1],
        }
    )
    spotify = pd.DataFrame(
        {
            "artist": ["Skream", "Mala", "Digital Mystikz"],
            "status": ["matched", "matched", "matched"],
            "match_method": ["track_search", "name_search", "track_search"],
            "spotify_artist_id": ["sk", "ma", "dm"],
            "spotify_name": ["Skream", "Mala", "Digital Mystikz"],
            "genres": [["Dubstep", "UK Garage"], ["Dubstep"], []],
        }
    )
    discogs = pd.DataFrame(
        {
            "track_key": ["Skream - Midnight", "Digital Mystikz - Anti War Dub"],
            "status": ["matched", "matched"],
            "genres": [["Electronic"], ["Electronic"]],
            "styles": [["Dubstep"], ["Dubstep", "Dub"]],
        }
    )
    tables = gt.build_all(tracks, sets, spotify, discogs)
    gt.write_all(tables, inputs=[TRACK_INPUT], root=tmp_path)  # through parquet, as in CI
    return tmp_path


@pytest.fixture
def payloads(silver_root):
    runs, track_run = ect.latest_genre_runs(silver_root)
    assert track_run == "R1"
    return ect.build_tables(
        *(pd.read_parquet(runs[name].data_path) for name in ect.TABLES), track_run
    )


def test_tables_are_plain_json_with_genres_per_source(payloads):
    json.dumps(payloads)  # no numpy values left
    artists = {a["name"]: a for a in payloads["artists"]["rows"]}
    assert payloads["artists"]["rows"][0]["name"] == "Skream"  # most played first
    skream = artists["Skream"]["genres"]
    assert skream["spotify"] == ["dubstep", "uk garage"]
    assert skream["own_discogs_styles"] == [{"tag": "dubstep", "n": 2}]  # Midnight, twice
    assert skream["played_1001"] == [{"tag": "dubstep", "n": 1}]  # what Skream played
    assert skream["sets_1001"] == [{"tag": "dubstep", "n": 1}, {"tag": "grime", "n": 1}]

    sets = {s["set_id"]: s for s in payloads["sets"]["rows"]}
    assert [s["set_id"] for s in payloads["sets"]["rows"]] == ["s2", "s1"]  # newest first
    assert sets["s1"]["title"] == "Skream Boiler Room London"
    assert sets["s1"]["genres"]["1001_set"] == ["dubstep", "grime"]
    assert sets["s1"]["genres"]["spotify_djs"] == ["dubstep", "uk garage"]

    s1 = next(r for r in payloads["tracklists"]["rows"] if r["set_id"] == "s1")["tracks"]
    assert [t["title"] for t in s1] == ["Midnight", "Anti War Dub", "Gone"]  # running order
    assert s1[1]["genres"] == {
        "1001": "dubstep",
        "discogs_genres": ["electronic"],
        "discogs_styles": ["dubstep", "dub"],
    }


def test_genre_runs_from_different_track_runs_are_refused(silver_root, payloads):
    other = "data/processed/silver/cleaned_boiler_room_data/run=R2/_manifest.json"
    tables = gt.build_all(
        pd.DataFrame(
            {
                "set_id": ["s9"],
                "DJ": ["X"],
                "DJ0": ["X"],
                "Artist0": ["Y"],
                "Artist": ["Y"],
                "TrackName": ["Z"],
                "Genre": [None],
            }
        ),  # fmt: skip
        None,
        None,
    )
    silver.write_silver_run(
        tables[gt.ARTIST_TABLE],
        inputs=[other],
        root=silver_root,
        now=datetime(2099, 1, 1, tzinfo=UTC),  # a later run, not the same second
        table=gt.ARTIST_TABLE,
        quality_check=lambda df, previous: [],
    )
    with pytest.raises(SystemExit, match="different track runs"):
        ect.latest_genre_runs(silver_root)


def test_publish_writes_the_pointer_last_and_skips_unchanged(tmp_path, payloads):
    storage = LocalStorage(tmp_path)
    pointer, written = ect.publish(payloads, storage)
    assert written and set(pointer["tables"]) == set(ect.TABLES)
    assert json.loads(storage.get(ect.LATEST_KEY)) == pointer
    assert ect.publish(payloads, storage) == (pointer, False)


@pytest.fixture
def tools(tmp_path, payloads):
    storage = LocalStorage(tmp_path)
    ect.publish(payloads, storage)
    data = SetListsLoader(storage).get()
    assert len(data.artists) == 3 and data.silver_run_id == "R1"
    return AgentTools(sample_graph(), data)


def test_genre_search_counts_tracks_per_source(tools):
    r = tools.genre_search("dubstep")
    assert r["matched_genres"] == {"1001": ["dubstep"], "discogs": ["dubstep"],
                                   "spotify": ["dubstep"]}  # fmt: skip
    # s1: Midnight (discogs + Skream's Spotify), Anti War Dub (1001 + discogs), Gone (Mala's
    # Spotify); s2: Midnight (discogs + Spotify)
    assert r["tracks"] == 4
    assert r["tracks_by_source"] == {"1001": 1, "discogs": 3, "spotify": 3}
    assert r["top_sets"][0] == {"set_id": "s1", "djs": ["Skream"], "date": "2020-01-01",
                                "tracks": 3}  # fmt: skip
    assert [a["label"] for a in r["artists_tagged"]] == ["Skream", "Mala"]

    only_1001 = tools.genre_search("dubstep", source="1001")
    assert only_1001["tracks"] == 1 and set(only_1001["matched_genres"]) == {"1001"}
    assert tools.genre_search("dubstep", year_from=2021)["tracks"] == 1


def test_genre_search_suggests_known_genres(tools):
    r = tools.genre_search("polka")
    assert "No genre matches" in r["note"] and "dubstep" in r["known_genres"]


def test_get_artist_and_get_sets_carry_genres(tools):
    a = tools.get_artist("Skream")
    assert a["genres"]["spotify"] == ["dubstep", "uk garage"]
    assert a["sets"] == 1 and a["spotify_match"] == "track_search"
    assert "note" in tools.get_artist("Nobody At All Zzz")

    found = tools.sets.sets_for_dj("skream")
    assert found[0].genre_counts["discogs_styles"][0] == ("dubstep", 2)
