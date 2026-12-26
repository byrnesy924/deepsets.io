"""Spotify artist genres (src/enrichment/spotify.py). No live calls."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from src.enrichment import spotify as sp
from src.storage import LocalStorage

# --- Matching -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Daft Punk", "daft punk"),
        ("Âme", "Ame"),
        ("Chase & Status", "Chase and Status"),
        ("Rollercoaster (NL)", "Rollercoaster"),
        ("The Blessed Madonna", "Blessed Madonna"),
        ("Fred again..", "Fred again"),
    ],
)
def test_artists_match(a, b):
    assert sp.artists_match(a, b)


@pytest.mark.parametrize(("a", "b"), [("Burial", "Burial Hex"), ("DJ Rashad", "Rashad")])
def test_artists_do_not_match(a, b):
    assert not sp.artists_match(a, b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Around The World", "Around the World - Radio Edit"),
        ("Sun", "Sun (Extended Mix)"),
        ("Marea (We've Lost Dancing)", "Marea (we've lost dancing)"),
        ("Starry Night", "Starry Night feat. Someone"),
    ],
)
def test_titles_match(a, b):
    assert sp.titles_match(a, b)


def test_titles_do_not_match():
    assert not sp.titles_match("Archangel", "Angel")
    assert not sp.titles_match("", "")


# --- Fakes ----------------------------------------------------------------------------------


class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    @property
    def ok(self):
        return self.status_code < 400

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


class FakeSession:
    """Answers GETs from ``route(path, params)``; tokens always succeed."""

    def __init__(self, route):
        self.route, self.gets, self.posts = route, [], 0

    def post(self, *a, **k):
        self.posts += 1
        return FakeResp(body={"access_token": f"t{self.posts}", "expires_in": 3600})

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append((url.removeprefix(sp.API), params))
        return self.route(url.removeprefix(sp.API), params)


def client(route) -> sp.SpotifyClient:
    return sp.SpotifyClient(
        "id", "secret", session=FakeSession(route), pause=0, sleep=lambda s: None
    )


def track_item(name, *artists):
    return {"name": name, "artists": [{"id": i, "name": n} for i, n in artists]}


# --- Client ---------------------------------------------------------------------------------


def test_client_retries_429_then_succeeds():
    answers = iter([FakeResp(429, headers={"Retry-After": "1"}), FakeResp(200, {"ok": 1})])
    c = client(lambda p, q: next(answers))
    assert c.get("/x", {}) == {"ok": 1}
    assert c.requests_made == 2
    assert [r["status"] for r in c.responses] == [429, 200]


def test_client_refreshes_token_on_401():
    answers = iter([FakeResp(401, {}), FakeResp(200, {"ok": 1})])
    c = client(lambda p, q: next(answers))
    assert c.get("/x", {}) == {"ok": 1}
    assert c.session.posts == 2


def test_client_stops_on_long_retry_after():
    c = client(lambda p, q: FakeResp(429, headers={"Retry-After": "3600"}))
    with pytest.raises(sp.SpotifyThrottled):
        c.get("/x", {})


def test_client_returns_none_on_400():
    assert client(lambda p, q: FakeResp(400, {"error": {}})).get("/x", {}) is None


# --- Lookup ---------------------------------------------------------------------------------


def test_resolve_takes_the_matching_artist_from_a_multi_artist_result():
    def route(path, params):
        return FakeResp(
            body={
                "tracks": {
                    "items": [
                        track_item("Other Song", ("x", "Skream")),
                        track_item("Pulse X", ("a1", "Benga"), ("a2", "Skream")),
                    ]
                }
            }
        )

    lk = sp.resolve_artist(client(route), "Skream", ["Pulse X"])
    assert (lk.status, lk.match_method, lk.spotify_artist_id) == ("matched", "track_search", "a2")
    assert lk.matched_track == "Pulse X"


def test_resolve_falls_back_to_a_unique_name_match():
    def route(path, params):
        if params["type"] == "track":
            return FakeResp(body={"tracks": {"items": []}})
        return FakeResp(
            body={
                "artists": {
                    "items": [{"id": "b", "name": "Kiasmos"}, {"id": "c", "name": "Kiasmos Two"}]
                }
            }
        )

    lk = sp.resolve_artist(client(route), "KIASMOS", ["Unknown"])
    assert (lk.status, lk.match_method, lk.spotify_artist_id) == ("matched", "name_search", "b")


def test_resolve_reports_ambiguous_names():
    def route(path, params):
        return FakeResp(
            body={"artists": {"items": [{"id": "b", "name": "Ross"}, {"id": "c", "name": "ROSS"}]}}
        )

    lk = sp.resolve_artist(client(route), "Ross", [])
    assert (lk.status, lk.spotify_artist_id) == ("ambiguous", None)


def test_fill_artist_details_batches_and_lowercases():
    def route(path, params):
        ids = params["ids"].split(",")
        return FakeResp(
            body={
                "artists": [
                    {
                        "id": i,
                        "name": i.upper(),
                        "genres": ["IDM "],
                        "popularity": 5,
                        "followers": {"total": 9},
                    }
                    for i in ids
                ]
            }
        )

    c = client(route)
    lookups = [sp.ArtistLookup(f"a{i}", "matched", "track_search", f"id{i}") for i in range(51)]
    lookups.append(sp.ArtistLookup("none", "no_match"))
    sp.fill_artist_details(c, lookups)
    assert len(c.session.gets) == 2  # 50 + 1
    assert lookups[0].genres == ["idm"] and lookups[0].followers == 9
    assert lookups[-1].genres == []


# --- Candidates and skipping ----------------------------------------------------------------


def test_candidates_include_djs_and_remixers_with_most_played_tracks_first():
    df = pd.DataFrame(
        {
            "TrackName": ["A", "B", "B", "C"],
            "Artist0": ["X", "X", "X", "Y"],
            "Artist1": [None, None, None, "X"],
            "RemixOrEdit0": [None, None, None, "R"],
            "DJ0": ["D", "D", "D", "D"],
        }
    )
    c = sp.candidates(df, per_artist=2)
    assert c["X"] == ["B", "A"]
    assert c["R"] == ["C"]
    assert c["D"] == []
    assert set(c) == {"X", "Y", "R", "D"}


def _known(now, rows):
    """rows: (artist, status, days ago, spotify id)."""
    return pd.DataFrame(
        {
            "artist": [r[0] for r in rows],
            "status": [r[1] for r in rows],
            "fetched_at": pd.to_datetime([now - timedelta(days=r[2]) for r in rows], utc=True),
            "spotify_artist_id": [r[3] for r in rows],
            "spotify_name": [r[0] for r in rows],
            "match_method": ["track_search" if r[3] else None for r in rows],
            "matched_track": [None for _ in rows],
        }
    )


def test_plan_orders_new_then_retries_then_refreshes():
    now = datetime(2026, 12, 26, tzinfo=UTC)
    known = _known(
        now,
        [
            ("fresh", "matched", 10, "f"),
            ("stale", "matched", 120, "s"),
            ("miss_recent", "no_match", 10, None),
            ("miss_old", "no_match", 40, None),
        ],
    )
    names = ["fresh", "stale", "miss_recent", "miss_old", "new"]
    plan = sp.plan_lookups(names, known, now)
    assert [(d.name, d.kind) for d in plan] == [
        ("new", sp.NEW),
        ("miss_old", sp.RETRY),
        ("stale", sp.REFRESH),
    ]
    assert plan[2].previous.spotify_artist_id == "s"
    assert sp.due(names, known, now) == ["new", "miss_old", "stale"]


def test_spread_is_fixed_per_artist_and_within_bounds():
    offsets = [sp._spread_days(f"artist {i}", 90) for i in range(500)]
    assert all(-15 <= o <= 15 for o in offsets)
    assert min(offsets) < -10 and max(offsets) > 10  # actually spread out
    assert sp._spread_days("Skream", 90) == sp._spread_days("Skream", 90)


def test_spread_staggers_one_days_answers():
    now = datetime(2026, 12, 26, tzinfo=UTC)
    names = [f"artist {i}" for i in range(300)]
    known = _known(now, [(n, "matched", 85, n) for n in names])
    share = len(sp.plan_lookups(names, known, now)) / len(names)
    assert 0.2 < share < 0.5  # 85 days old: due only where the offset is below -5 days


def test_matched_without_an_id_is_searched_again():
    now = datetime(2026, 12, 26, tzinfo=UTC)
    known = _known(now, [("odd", "matched", 120, None)])
    assert [d.kind for d in sp.plan_lookups(["odd"], known, now)] == [sp.RETRY]


# --- Run ------------------------------------------------------------------------------------


def _route(path, params):
    if path == "/artists":
        return FakeResp(body={"artists": [{"id": "s1", "name": "Skream", "genres": ["dubstep"]}]})
    if params["type"] == "track":
        return FakeResp(
            body={"tracks": {"items": [track_item("Midnight Request Line", ("s1", "Skream"))]}}
        )
    return FakeResp(body={"artists": {"items": []}})


def test_run_writes_parts_manifest_and_skips_on_rerun(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "PART_SIZE", 2)
    storage = LocalStorage(tmp_path)
    cands = {"Skream": ["Midnight Request Line"], "Nobody": [], "Forced": []}
    m = sp.run(
        client(_route), storage, cands, silver_run_id="S", overrides={"Forced": None}, run_id="R1"
    )
    assert (m["written"], m["parts"], m["stopped"]) == (3, 2, None)
    keys = storage.list(f"{sp.PREFIX}/run=R1/")
    assert f"{sp.PREFIX}/run=R1/manifest.json" in keys
    lines = gzip.decompress(storage.get(f"{sp.PREFIX}/run=R1/part-0001-responses.jsonl.gz"))
    assert all(json.loads(x)["status"] == 200 for x in lines.decode().splitlines())

    view = sp.load_artist_lookups(storage).set_index("artist")
    assert list(view.loc["Skream", "genres"]) == ["dubstep"]
    assert view.loc["Nobody", "status"] == "no_match"
    assert view.loc["Forced", "status"] == "override_none"

    again = sp.run(client(_route), storage, cands, silver_run_id="S", run_id="R2")
    assert (again["due"], again["requests"]) == (0, 0)


def test_run_keeps_finished_parts_when_throttled(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "PART_SIZE", 1)
    calls = {"n": 0}

    def route(path, params):
        calls["n"] += 1
        if calls["n"] > 2:
            return FakeResp(429, headers={"Retry-After": "9999"})
        return _route(path, params)

    storage = LocalStorage(tmp_path)
    m = sp.run(
        client(route),
        storage,
        {"Skream": ["Midnight Request Line"], "Zomby": []},
        silver_run_id="S",
        run_id="R",
    )
    assert m["written"] == 1 and m["stopped"]
    assert list(sp.load_artist_lookups(storage)["artist"]) == ["Skream"]


def test_report_summarises():
    df = pd.DataFrame(
        [
            asdict_
            for asdict_ in (
                {
                    "artist": "a",
                    "status": "matched",
                    "match_method": "track_search",
                    "genres": ["idm"],
                },
                {"artist": "b", "status": "no_match", "match_method": None, "genres": []},
            )
        ]
    )
    text = sp.report(df)
    assert "matched with genres: 1 of 1" in text and "idm (1)" in text


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("Glitter", True),
        ("?????GLITTER??", False),
        ("206", False),
        ("4x4", False),
        ("19.85", False),
        ("45 Acp", True),
        ("A Guy Called Gerald", True),
    ],
)
def test_name_search_ok(name, ok):
    assert sp.name_search_ok(name) is ok


def test_resolve_skips_name_search_for_weak_names():
    c = client(lambda p, q: FakeResp(body={"tracks": {"items": []}}))
    lk = sp.resolve_artist(c, "206", ["Unknown"])
    assert lk.status == "no_match"
    assert [q["type"] for _, q in c.session.gets] == ["track"]


def test_lookups_drop_name_matches_the_rule_now_rejects(tmp_path):
    storage = LocalStorage(tmp_path)
    rows = [
        sp.ArtistLookup("4x4", "matched", "name_search", "x"),
        sp.ArtistLookup("Glitter", "matched", "name_search", "g"),
    ]
    sp._write_part(storage, "R", 1, client(lambda p, q: None), rows)
    assert list(sp.load_artist_lookups(storage)["artist"]) == ["Glitter"]


def test_run_stops_starting_parts_after_the_time_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "PART_SIZE", 1)
    ticks = iter([0.0, 0.0, 30.0, 61.0])  # deadline set at 0 + 60; checks at 0, 30, 61
    cands = {"Skream": ["Midnight Request Line"], "Zomby": [], "Kode Nine": []}
    m = sp.run(
        client(_route),
        LocalStorage(tmp_path),
        cands,
        silver_run_id="S",
        max_minutes=1,
        clock=lambda: next(ticks),
    )
    assert m["written"] == 2 and "time budget" in m["stopped"]


def test_refresh_reuses_the_id_without_searching(tmp_path):
    storage = LocalStorage(tmp_path)
    old = sp.ArtistLookup("Skream", "matched", "track_search", "s1", "Skream", "Midnight")
    old.fetched_at = "2026-01-01T00:00:00+00:00"
    sp._write_part(storage, "R0", 1, client(lambda p, q: None), [old])
    c = client(_route)
    m = sp.run(c, storage, {"Skream": ["Midnight Request Line"]}, silver_run_id="S", run_id="R1")
    assert [p for p, _ in c.session.gets] == ["/artists"]
    assert m["counts"][sp.REFRESH] == 1
    view = sp.load_artist_lookups(storage).set_index("artist")
    assert view.loc["Skream", "match_method"] == "track_search"
    assert list(view.loc["Skream", "genres"]) == ["dubstep"]


def test_refresh_searches_again_when_spotify_drops_the_id(tmp_path):
    storage = LocalStorage(tmp_path)
    old = sp.ArtistLookup("Skream", "matched", "track_search", "gone", "Skream")
    old.fetched_at = "2026-01-01T00:00:00+00:00"
    sp._write_part(storage, "R0", 1, client(lambda p, q: None), [old])
    c = client(_route)  # /artists answers only for s1
    sp.run(c, storage, {"Skream": ["Midnight Request Line"]}, silver_run_id="S", run_id="R1")
    assert [p for p, _ in c.session.gets] == ["/artists", "/search", "/artists"]
    assert (
        sp.load_artist_lookups(storage).set_index("artist").loc["Skream", "spotify_artist_id"]
        == "s1"
    )


def test_a_token_timeout_is_retried():
    import requests

    session = FakeSession(lambda p, q: FakeResp(200, {"ok": 1}))
    real_post, calls = session.post, {"n": 0}

    def flaky_post(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise requests.ReadTimeout("token endpoint slow")
        return real_post(*a, **k)

    session.post = flaky_post
    c = sp.SpotifyClient("id", "secret", session=session, pause=0, sleep=lambda s: None)
    assert c.get("/x", {}) == {"ok": 1}
    assert calls["n"] == 2


def test_run_stops_cleanly_when_a_request_keeps_failing(tmp_path):
    import requests

    def route(path, params):
        raise requests.ConnectionError("down")

    storage = LocalStorage(tmp_path)
    m = sp.run(client(route), storage, {"Skream": ["Midnight"]}, silver_run_id="S", run_id="R")
    assert m["written"] == 0 and "gave up" in m["stopped"]
    assert f"{sp.PREFIX}/run=R/manifest.json" in storage.list(sp.PREFIX)
