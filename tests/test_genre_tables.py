"""Genre joins and the artist table (src/enrichment/genre_tables.py)."""

from __future__ import annotations

import pandas as pd
import pytest

from src import silver
from src.enrichment import genre_tables as gt
from src.silver_quality import QualityError


@pytest.fixture
def tracks():
    return pd.DataFrame(
        {
            "set_id": ["s1", "s1", "s1", "s2"],
            "DJ": ["Skream", "Skream", "Skream", "Mala"],
            "DJ0": ["Skream", "Skream", "Skream", "Mala"],
            "Date": ["2020-01-01", "2020-01-01", "2020-01-01", "2021-05-05"],
            "Number": [1, 2, 3, 1],
            "TrackName": ["Anti War Dub", "Midnight", "Anti War Dub", "Midnight"],
            "Artist": ["Digital Mystikz", "Skream", "Digital Mystikz", "Skream"],
            "Genre": ["Dubstep", "Dubstep ", None, "Dub"],
            "Artist0": ["Digital Mystikz", "Skream", "Digital Mystikz", "Skream"],
            "Artist1": [None, "Benga", None, None],
            "RemixOrEdit0": [None, None, "Mala", None],
        }
    )


@pytest.fixture
def sets():
    return pd.DataFrame(
        {
            "set_id": ["s1", "s2"],
            "DJ": ["Skream", "Mala"],
            "DJ0": ["Skream", "Mala"],
            "date": ["2020-01-01", "2021-05-05"],
            "genres": ["Dubstep|Grime", ""],
        }
    )


@pytest.fixture
def lookups():
    return pd.DataFrame(
        {
            "artist": ["Skream", "Mala", "Benga", "Digital Mystikz"],
            "status": ["matched", "matched", "no_match", "matched"],
            "match_method": ["track_search", "name_search", None, "track_search"],
            "spotify_artist_id": ["sk", "ma", None, "dm"],
            "spotify_name": ["Skream", "Mala", None, "Digital Mystikz"],
            "genres": [["Dubstep", "UK Garage"], ["dubstep"], [], []],
        }
    )


def test_helpers():
    assert gt.tag("  Drum  &  Bass ") == "drum & bass"
    assert gt.tag(float("nan")) is None
    assert gt.split_tags("House|techno| |House") == ["house", "techno"]
    assert gt.counts(["b", "a", "b"]) == [{"tag": "b", "n": 2}, {"tag": "a", "n": 1}]


def test_enrich_tracks(tracks, sets, lookups):
    out = gt.enrich_tracks(tracks, sets, gt.spotify_genres(lookups))
    assert len(out) == len(tracks)
    assert out["genre_1001"].fillna("-").tolist() == ["dubstep", "dubstep", "-", "dub"]
    assert out.loc[0, "set_genres_1001"] == ["dubstep", "grime"]
    assert out.loc[3, "set_genres_1001"] == []
    assert out.loc[1, "artist_genres_spotify"] == ["dubstep", "uk garage"]  # Skream + Benga
    assert out.loc[2, "artist_genres_spotify"] == ["dubstep"]  # Mala as remixer
    assert list(tracks.columns) == list(out.columns[: len(tracks.columns)])


def test_enrich_tracks_without_set_id(tracks, lookups):
    out = gt.enrich_tracks(tracks.drop(columns="set_id"), None, gt.spotify_genres(lookups))
    assert out["set_genres_1001"].map(len).sum() == 0


def test_enrich_sets(tracks, sets, lookups):
    out = gt.enrich_sets(sets, tracks, gt.spotify_genres(lookups)).set_index("set_id")
    assert out.loc["s1", "track_genre_counts_1001"] == [{"tag": "dubstep", "n": 2}]
    assert out.loc["s1", "artist_genre_counts_spotify"] == [
        {"tag": "dubstep", "n": 2},
        {"tag": "uk garage", "n": 1},
    ]
    assert out.loc["s1", "dj_genres_spotify"] == ["dubstep", "uk garage"]
    assert out.loc["s2", "genres"] == ""


def test_artist_table(tracks, sets, lookups):
    a = gt.build_artist_table(tracks, sets, lookups).set_index("artist")
    assert set(a.index) == {"Skream", "Mala", "Benga", "Digital Mystikz"}
    assert a.loc["Skream", "roles"] == ["artist", "dj"]
    assert a.loc["Mala", "roles"] == ["dj", "remixer"]
    sk = a.loc["Skream"]
    assert (sk.track_count, sk.play_count, sk.set_count) == (1, 2, 1)
    assert sk.first_set_date == sk.last_set_date == "2020-01-01"
    assert sk.genres_spotify == ["dubstep", "uk garage"]
    assert sk.track_genre_counts_1001 == [{"tag": "dub", "n": 1}, {"tag": "dubstep", "n": 1}]
    assert sk.played_genre_counts_1001 == [{"tag": "dubstep", "n": 2}]
    assert sk.set_genre_counts_1001 == [{"tag": "dubstep", "n": 1}, {"tag": "grime", "n": 1}]
    assert sk.track_set_genre_counts_1001 == [
        {"tag": "dubstep", "n": 1},
        {"tag": "grime", "n": 1},
    ]
    dm = a.loc["Digital Mystikz"]
    assert (dm.track_count, dm.play_count, dm.set_count) == (1, 2, 0)
    assert dm.spotify_artist_id == "dm" and dm.genres_spotify == []
    assert pd.isna(a.loc["Benga", "spotify_artist_id"])  # no_match lookups are not joined


def test_artist_table_without_lookups(tracks):
    a = gt.build_artist_table(tracks, None, None)
    assert a["genres_spotify"].map(len).sum() == 0
    assert list(a.columns) == list(gt.ARTIST_COLUMNS)


def test_write_all_writes_three_runs_and_reuses_unchanged(tmp_path, tracks, sets, lookups):
    tables = gt.build_all(tracks, sets, lookups)
    first = gt.write_all(tables, inputs=[], root=tmp_path)
    assert set(first) == {gt.TRACKS_TABLE, gt.SETS_TABLE, gt.ARTIST_TABLE}
    assert all(written for _, written in first.values())
    back = pd.read_parquet(first[gt.ARTIST_TABLE][0].data_path).set_index("artist")
    assert list(back.loc["Skream", "genres_spotify"]) == ["dubstep", "uk garage"]
    assert back.loc["Skream", "set_genre_counts_1001"][0] == {"tag": "dubstep", "n": 1}
    again = gt.write_all(gt.build_all(tracks, sets, lookups), inputs=[], root=tmp_path)
    assert not any(written for _, written in again.values())
    assert (
        silver.latest_silver_run(tmp_path, gt.ARTIST_TABLE).run_id
        == first[gt.ARTIST_TABLE][0].run_id
    )


def test_artist_quality_rejects_duplicates(tmp_path, tracks):
    a = gt.build_artist_table(tracks, None, None)
    with pytest.raises(QualityError):
        gt.write_all({gt.ARTIST_TABLE: pd.concat([a, a.head(1)])}, inputs=[], root=tmp_path)


@pytest.fixture
def discogs():
    return pd.DataFrame(
        {
            "track_key": ["Skream - Midnight", "Digital Mystikz - Anti War Dub", "Mala - Gone"],
            "status": ["matched", "matched", "no_match"],
            "genres": [["Electronic"], ["Electronic"], []],
            "styles": [["Dubstep"], ["Dubstep", "Dub"], []],
        }
    )


def test_discogs_joins_onto_all_three_tables(tracks, sets, lookups, discogs):
    tables = gt.build_all(tracks, sets, lookups, discogs)
    t = tables[gt.TRACKS_TABLE]
    assert t.loc[0, "styles_discogs"] == ["dubstep", "dub"]  # Digital Mystikz - Anti War Dub
    assert t.loc[1, "genres_discogs"] == ["electronic"]
    s = tables[gt.SETS_TABLE].set_index("set_id")
    assert s.loc["s1", "track_style_counts_discogs"] == [
        {"tag": "dubstep", "n": 3},
        {"tag": "dub", "n": 2},
    ]
    assert s.loc["s2", "track_genre_counts_discogs"] == [{"tag": "electronic", "n": 1}]
    a = tables[gt.ARTIST_TABLE].set_index("artist")
    assert a.loc["Skream", "track_style_counts_discogs"] == [{"tag": "dubstep", "n": 2}]
    assert a.loc["Skream", "played_style_counts_discogs"] == [
        {"tag": "dubstep", "n": 3},
        {"tag": "dub", "n": 2},
    ]
    assert a.loc["Benga", "track_genre_counts_discogs"] == [{"tag": "electronic", "n": 1}]


def test_without_discogs_the_columns_are_empty(tracks, sets, lookups):
    tables = gt.build_all(tracks, sets, lookups)
    assert tables[gt.TRACKS_TABLE]["styles_discogs"].map(len).sum() == 0
    assert tables[gt.SETS_TABLE]["track_style_counts_discogs"].map(len).sum() == 0
