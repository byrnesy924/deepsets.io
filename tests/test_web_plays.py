import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src import publish_graph as pg
from src import web_plays as wp
from src.network_analytics import create_edglist

# Shared with the Worker's tests (web/worker/plays.test.ts): it must find every edge here.
SAMPLE = Path(__file__).parents[1] / "docs" / "contract" / "plays.v1.sample.json"


def _row(date, number, track, **names):
    return {"Date": date, "Number": number, "TrackName": track, **names}


@pytest.fixture
def df():
    return pd.DataFrame(
        [
            _row("2019-03-02", 2.0, "Second", DJ0="Ben UFO", Artist0="Joy Orbison"),
            _row("2019-03-02", 1.0, "First", DJ0="Ben UFO", Artist0="Joy Orbison"),
            _row("2021-05-01", 1.0, np.nan, DJ0="Ben UFO", Artist0="Joy Orbison"),
            _row("2020-01-01", 3.0, "Tune (Coki Remix)", DJ0="Skream", DJ1="Benga",
                 Artist0="Mala", Artist1="Björk", RemixOrEdit0="Coki"),
        ]
    )  # fmt: skip


def _edges(shards):
    return {key: plays for data in shards.values() for key, plays in json.loads(data).items()}


def test_every_edge_has_exactly_weight_plays(df):
    edges, _ = create_edglist(df)
    plays = _edges(wp.build_plays(df))
    expected = {wp.edge_key(e.EdgeType, e.Source, e.Target): e.Weight for e in edges.itertuples()}
    assert {key: len(rows) for key, rows in plays.items()} == expected


def test_records_newest_first_with_unknown_tracks(df):
    plays = _edges(wp.build_plays(df))[wp.edge_key("played", "Ben UFO", "Joy Orbison")]
    assert [(p["date"], p["position"], p["track"]) for p in plays] == [
        ("2021-05-01", 1, "ID"),
        ("2019-03-02", 1, "First"),
        ("2019-03-02", 2, "Second"),
    ]
    assert "remixer" not in plays[0]


def test_record_lists_all_djs_artists_and_remixer(df):
    (play,) = _edges(wp.build_plays(df))[wp.edge_key("b2b", "Benga", "Skream")]
    assert play["dj"] == ["Skream", "Benga"]
    assert (play["artist"], play["remixer"]) == ("Mala & Björk", "Coki")


def test_hash_follows_content_even_when_the_graph_is_unchanged(df):
    before = wp.plays_hash(wp.build_plays(df))
    assert wp.plays_hash(wp.build_plays(df)) == before
    df.loc[0, "TrackName"] = "Second (fixed)"
    assert wp.plays_hash(wp.build_plays(df)) != before


def test_shared_sample_matches(df):
    """Regenerate deliberately: ``UPDATE_CONTRACT_SAMPLE=1``."""
    shards = {name: json.loads(data) for name, data in wp.build_plays(df).items()}
    if os.environ.get("UPDATE_CONTRACT_SAMPLE") == "1":
        text = json.dumps(shards, ensure_ascii=False, indent=2) + "\n"
        SAMPLE.write_text(text, encoding="utf-8")
    assert json.loads(SAMPLE.read_text(encoding="utf-8")) == shards


def test_publish_uploads_plays_and_retention_removes_them(tmp_path):
    from tests.test_publish_graph import PLAYS, STATE, make_graph

    public = pg.LocalStorage(tmp_path / "public")
    env = {"public": public, "private": pg.LocalStorage(tmp_path / "private"), "cdn": pg.NoCdn()}
    versions = []
    for i in range(3):
        graph, manifest = make_graph(i, f"2026010{i + 1}T000000Z")
        pg.publish(graph, STATE, manifest, plays=PLAYS, keep=2, **env)
        versions.append(manifest["graphVersion"])

    assert public.list(f"plays/v1/{versions[0]}/") == []
    assert public.list(f"plays/v1/{versions[2]}/") == [
        pg.plays_key(versions[2], name) for name in sorted(PLAYS)
    ]


def test_publish_refuses_plays_from_another_export(tmp_path):
    from tests.test_publish_graph import STATE, make_graph

    graph, manifest = make_graph()
    public = pg.LocalStorage(tmp_path / "public")
    with pytest.raises(pg.PublishError, match="playsHash"):
        pg.publish(graph, STATE, manifest, plays={}, public=public, private=public, cdn=pg.NoCdn())
    assert public.list() == []
