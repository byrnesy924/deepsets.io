import json
import os
from pathlib import Path

import pandas as pd
import pytest

from src import publish_graph as pg
from src import web_sets as ws
from src.graph_contract import content_hash
from src.network_analytics import create_edglist

# Shared with the front end's tests (web/src/datasource/setsContract.test.ts).
SAMPLE = Path(__file__).parents[1] / "docs" / "contract" / "sets.v1.sample.json"


def _row(set_id, date, **names):
    url = f"https://www.1001tracklists.com/tracklist/{set_id}/x.html"
    return {"set_id": set_id, "set_url": url, "Date": date, **names}


@pytest.fixture
def df():
    return pd.DataFrame(
        [
            _row("s1", "2019-03-02", DJ="Ben UFO", DJ0="Ben UFO", Artist0="Joy Orbison"),
            _row("s1", "2019-03-02", DJ="Ben UFO", DJ0="Ben UFO", Artist0="Ben UFO"),
            _row("s2", "2021-05-01", DJ="Skream & Benga", DJ0="Skream", DJ1="Benga",
                 Artist0="Joy Orbison", RemixOrEdit0="Ben UFO"),
            _row("s3", "2020-01-01", DJ="Joy Orbison", DJ0="Joy Orbison", Artist0="Mala"),
        ]
    )  # fmt: skip


@pytest.fixture
def details():
    return pd.DataFrame(
        {
            "set_id": ["s1", "s2"],
            "set_url": [
                f"https://www.1001tracklists.com/tracklist/{s}/x.html" for s in ("s1", "s2")
            ],
            "title": ["Ben UFO @ Boiler Room London 2019-03-02", None],
            "event": ["London", None],
            "duration_seconds": pd.array([3486, None], dtype="Int64"),
            "youtube_url": ["https://www.youtube.com/watch?v=AAAAAAAAAAA", None],
        }
    )


def _nodes(df):
    return create_edglist(df)[1]["Node"]


def _build(df, details):
    return json.loads(ws.build_sets(df, details, _nodes(df)))


def test_sets_newest_first_with_details_where_known(df, details):
    body = _build(df, details)
    assert [s["id"] for s in body["sets"]] == ["s2", "s3", "s1"]
    s1 = body["sets"][2]
    assert s1 == {
        "id": "s1",
        "date": "2019-03-02",
        "title": "Ben UFO @ Boiler Room London 2019-03-02",
        "url": "https://www.1001tracklists.com/tracklist/s1/x.html",
        "event": "London",
        "duration": 3486,
        "youtube": "https://www.youtube.com/watch?v=AAAAAAAAAAA",
    }
    # No details: the DJ string is the title and optional fields are left out.
    assert body["sets"][0] == {
        "id": "s2",
        "date": "2021-05-01",
        "title": "Skream & Benga",
        "url": "https://www.1001tracklists.com/tracklist/s2/x.html",
    }


def test_played_and_appears_in_by_node_id(df, details):
    body = _build(df, details)
    title = {i: s["id"] for i, s in enumerate(body["sets"])}
    played = {k: [title[i] for i in v] for k, v in body["played"].items()}
    appears = {k: [title[i] for i in v] for k, v in body["appearsIn"].items()}
    assert played == {"Benga": ["s2"], "Skream": ["s2"], "Ben UFO": ["s1"], "Joy Orbison": ["s3"]}
    # Ben UFO's own track in their own set (s1) is not repeated under appearsIn.
    assert appears == {"Ben UFO": ["s2"], "Joy Orbison": ["s2", "s1"], "Mala": ["s3"]}


def test_only_graph_nodes_are_listed(df, details):
    data = ws.build_sets(df, details, ["Ben UFO"])
    body = json.loads(data)
    assert set(body["played"]) | set(body["appearsIn"]) == {"Ben UFO"}
    assert len(body["sets"]) == 3  # sets are kept; only the index is filtered


def test_without_details_or_set_id(df):
    assert len(_build(df, None)["sets"]) == 3
    assert ws.build_sets(df.drop(columns="set_id"), None, _nodes(df)) is None


def test_hash_follows_content(df, details):
    before = ws.sets_hash(ws.build_sets(df, details, _nodes(df)))
    assert ws.sets_hash(ws.build_sets(df, details, _nodes(df))) == before
    details.loc[0, "youtube_url"] = "https://www.youtube.com/watch?v=BBBBBBBBBBB"
    assert ws.sets_hash(ws.build_sets(df, details, _nodes(df))) != before


def test_shared_sample_matches(df, details):
    """Regenerate deliberately: ``UPDATE_CONTRACT_SAMPLE=1``."""
    body = _build(df, details)
    if os.environ.get("UPDATE_CONTRACT_SAMPLE") == "1":
        text = json.dumps(body, ensure_ascii=False, indent=2) + "\n"
        SAMPLE.write_text(text, encoding="utf-8")
    assert json.loads(SAMPLE.read_text(encoding="utf-8")) == body


def _graph_with_sets(sets: bytes, variant: int = 0, stamp: str = "20260101T000000Z"):
    from tests.test_publish_graph import make_graph

    graph, _ = make_graph(variant, stamp)
    payload = json.loads(graph)
    payload.pop("graphVersion")
    payload["setsHash"] = ws.sets_hash(sets)
    payload["graphVersion"] = f"{stamp}-{content_hash(payload)[:8]}"
    manifest = {"graphVersion": payload["graphVersion"]}
    return json.dumps(payload, separators=(",", ":")).encode("utf-8"), manifest


def test_publish_uploads_sets_and_retention_removes_them(tmp_path):
    from tests.test_publish_graph import PLAYS, STATE

    sets = b'{"schemaVersion":1,"sets":[],"played":{},"appearsIn":{}}'
    public = pg.LocalStorage(tmp_path / "public")
    env = {"public": public, "private": pg.LocalStorage(tmp_path / "private"), "cdn": pg.NoCdn()}
    versions = []
    for i in range(3):
        graph, manifest = _graph_with_sets(sets, i, f"2026010{i + 1}T000000Z")
        pg.publish(graph, STATE, manifest, plays=PLAYS, sets=sets, keep=2, **env)
        versions.append(manifest["graphVersion"])

    assert public.get(pg.sets_key(versions[2])) == sets
    assert public.get(pg.sets_key(versions[0])) is None
    assert pg.published_versions(public) == versions[1:]  # .sets.json isn't a version


def test_publish_refuses_missing_or_foreign_sets(tmp_path):
    from tests.test_publish_graph import PLAYS, STATE

    graph, manifest = _graph_with_sets(b"{}")
    public = pg.LocalStorage(tmp_path / "public")
    env = {"public": public, "private": public, "cdn": pg.NoCdn()}
    for sets in (None, b"{ }"):
        with pytest.raises(pg.PublishError, match="setsHash"):
            pg.publish(graph, STATE, manifest, plays=PLAYS, sets=sets, **env)
    assert public.list() == []
