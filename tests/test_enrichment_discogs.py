"""Discogs track genres and styles (src/enrichment/discogs.py). No live calls."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from src.enrichment import discogs as dg
from src.storage import LocalStorage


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


class FakeSession:
    def __init__(self, route):
        self.route, self.gets = route, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append((url.removeprefix(dg.API), params, headers))
        return self.route(params)


def client(route) -> dg.DiscogsClient:
    return dg.DiscogsClient("tok", session=FakeSession(route), pause=0, sleep=lambda s: None)


def result(title, rid=1, genre=("Electronic",), style=("Dubstep",), year="2006"):
    return {"id": rid, "title": title, "genre": list(genre), "style": list(style), "year": year}


def track(artist="Skream", title="Midnight Request Line", credited=None, plays=1):
    credited = tuple(credited or [artist])
    return dg.Track(dg.track_key(artist, title), artist, title, credited, plays)


# --- Matching -------------------------------------------------------------------------------


def test_release_artists():
    assert dg.release_artists("Skream & Benga - Pulse X") == ("Skream & Benga", ["Skream", "Benga"])
    assert dg.release_artists("Burial (2) - Untrue")[1] == ["Burial (2)"]
    assert dg.release_artists("No separator") == ("", [])


def test_match_prefers_the_release_artist_over_a_compilation():
    results = [
        result("Various - Dubstep Allstars", rid=1),
        result("Someone Else - Midnight", rid=2),
        result("Benga & Skream - Skream!", rid=3),
    ]
    r, method = dg.match_result(track(), results)
    assert (r["id"], method) == (3, "release_artist_partial")  # a shared credit


def test_match_strips_discogs_name_numbers_and_falls_back_to_compilations():
    r, method = dg.match_result(track("Burial", "Archangel"), [result("Burial (2) - Untrue", 7)])
    assert (r["id"], method) == (7, "release_artist")
    r, method = dg.match_result(track(), [result("X - Y", 1), result("Various - Comp", 2)])
    assert (r["id"], method) == (2, "compilation")
    assert dg.match_result(track(), [result("X - Y")]) is None


def test_match_uses_any_credited_artist_including_remixers():
    t = track("Ruff Sqwad", "Functions On The Low", credited=["Ruff Sqwad", "XTC"])
    r, method = dg.match_result(t, [result("XTC - Functions (Remix)", 5)])
    assert (r["id"], method) == (5, "release_artist")


def test_lookup_track_searches_by_first_artist_and_cleans_tags():
    c = client(
        lambda p: FakeResp(
            body={"results": [result("Skream - Skream!", style=[" Dubstep ", "Dub"])]}
        )
    )
    lk = dg.lookup_track(c, track(credited=["Skream", "Benga"]))
    _, params, headers = c.session.gets[0]
    assert params["artist"] == "Skream" and params["track"] == "Midnight Request Line"
    assert headers["Authorization"] == "Discogs token=tok"
    assert (lk.status, lk.genres, lk.styles, lk.year) == (
        "matched",
        ["electronic"],
        ["dubstep", "dub"],
        2006,
    )


def test_lookup_track_no_match():
    lk = dg.lookup_track(client(lambda p: FakeResp(body={"results": []})), track())
    assert (lk.status, lk.discogs_release_id, lk.styles) == ("no_match", None, [])


# --- Client ---------------------------------------------------------------------------------


def test_client_waits_out_429_then_succeeds():
    answers = iter([FakeResp(429), FakeResp(200, {"results": []})])
    waits = []
    c = dg.DiscogsClient(
        "t", session=FakeSession(lambda p: next(answers)), pause=0, sleep=waits.append
    )
    assert c.get("/database/search", {}) == {"results": []}
    assert dg.RATE_LIMIT_WAIT in waits


def test_client_stops_after_repeated_429():
    with pytest.raises(dg.DiscogsThrottled):
        client(lambda p: FakeResp(429)).get("/database/search", {})


def test_client_backs_off_when_the_window_is_used_up():
    waits = []
    c = dg.DiscogsClient(
        "t",
        session=FakeSession(lambda p: FakeResp(200, {}, {"X-Discogs-Ratelimit-Remaining": "0"})),
        pause=0,
        sleep=waits.append,
    )
    c.get("/x", {})
    assert waits == [dg.RATE_LIMIT_WAIT]


# --- Candidates and planning ----------------------------------------------------------------


def test_candidates_are_unique_tracks_most_played_first():
    df = pd.DataFrame(
        {
            "Artist": ["Skream", "Skream", "Mala", None, "Mala"],
            "TrackName": ["Midnight", "Midnight", "Alicia", "x", "Changes"],
            "Artist0": ["Skream", "Skream", "Mala", None, "Mala"],
            "Artist1": [None, None, None, None, None],
            "RemixOrEdit0": [None, None, "Coki", None, None],
        }
    )
    c = dg.candidates(df)
    assert list(c) == ["Skream - Midnight", "Mala - Alicia", "Mala - Changes"]
    assert c["Skream - Midnight"].plays == 2
    assert c["Mala - Alicia"].credited == ("Mala", "Coki")


def test_plan_orders_new_then_retries_then_refreshes():
    now = datetime(2026, 12, 26, tzinfo=UTC)
    days = {"fresh": 30, "stale": 500, "miss_recent": 10, "miss_old": 90}
    known = pd.DataFrame(
        {
            "track_key": list(days),
            "status": ["matched", "matched", "no_match", "no_match"],
            "fetched_at": pd.to_datetime(
                [now - timedelta(days=d) for d in days.values()], utc=True
            ),
        }
    )
    plan = dg.plan_lookups(["fresh", "stale", "miss_recent", "miss_old", "new"], known, now)
    assert plan == [("new", dg.NEW), ("miss_old", dg.RETRY), ("stale", dg.REFRESH)]


# --- Run ------------------------------------------------------------------------------------


def _route(params):
    if params["track"] == "Midnight":
        return FakeResp(body={"results": [result("Skream - Skream!")]})
    return FakeResp(body={"results": []})


def test_run_writes_parts_and_skips_on_rerun(tmp_path, monkeypatch):
    monkeypatch.setattr(dg, "PART_SIZE", 1)
    storage = LocalStorage(tmp_path)
    cands = {t.key: t for t in (track("Skream", "Midnight"), track("Mala", "Alicia"))}
    m = dg.run(client(_route), storage, cands, silver_run_id="S", run_id="R1")
    assert (m["written"], m["parts"], m["counts"]["release_artist"]) == (2, 2, 1)
    view = dg.load_track_lookups(storage).set_index("track_key")
    assert list(view.loc["Skream - Midnight", "styles"]) == ["dubstep"]
    assert view.loc["Mala - Alicia", "status"] == "no_match"
    again = dg.run(client(_route), storage, cands, silver_run_id="S", run_id="R2")
    assert (again["due"], again["requests"]) == (0, 0)


def test_run_keeps_a_throttled_parts_finished_lookups(tmp_path):
    calls = {"n": 0}

    def route(params):
        calls["n"] += 1
        return _route(params) if calls["n"] == 1 else FakeResp(429)

    storage = LocalStorage(tmp_path)
    cands = {t.key: t for t in (track("Skream", "Midnight"), track("Mala", "Alicia"))}
    m = dg.run(client(route), storage, cands, silver_run_id="S", run_id="R")
    assert m["written"] == 1 and m["stopped"]
    assert list(dg.load_track_lookups(storage)["track_key"]) == ["Skream - Midnight"]


def test_run_time_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(dg, "PART_SIZE", 1)
    ticks = iter([0.0, 0.0, 61.0])
    cands = {t.key: t for t in (track("Skream", "Midnight"), track("Mala", "Alicia"))}
    m = dg.run(
        client(_route),
        LocalStorage(tmp_path),
        cands,
        silver_run_id="S",
        max_minutes=1,
        clock=lambda: next(ticks),
    )
    assert m["written"] == 1 and "time budget" in m["stopped"]


def test_match_prefers_a_whole_credit_over_a_split_release():
    t = track("Crystal Waters", "Gypsy Woman")
    results = [
        result("Banderas / Crystal Waters - She Sells", 1),
        result("Crystal Waters - Surprise", 2),
    ]
    assert dg.match_result(t, results)[0]["id"] == 2
    r, method = dg.match_result(t, results[:1])
    assert (r["id"], method) == (1, "release_artist_partial")


def test_match_prefers_a_split_release_over_a_compilation():
    t = track("Crystal Waters", "Gypsy Woman")
    results = [result("Various - Comp", 1), result("Banderas / Crystal Waters - X", 2)]
    assert dg.match_result(t, results) == (results[1], "release_artist_partial")


def test_bare_title():
    assert dg.bare_title("Fable (Director's Cut Signature Mix)") == "Fable"
    assert dg.bare_title("Broken Heart [DJ Rashad Refix]") == "Broken Heart"
    assert dg.bare_title("(Untitled)") == ""


def test_lookup_retries_with_the_bare_title_only_when_nothing_matches():
    def route(params):
        hits = {"Fable": [result("Lil' Louis - Fable", 9)]}
        return FakeResp(body={"results": hits.get(params["track"], [])})

    c = client(route)
    lk = dg.lookup_track(c, track("Lil' Louis", "Fable (Director's Cut Signature Mix)"))
    assert [p["track"] for _, p, _ in c.session.gets] == [
        "Fable (Director's Cut Signature Mix)",
        "Fable",
    ]
    assert (lk.status, lk.discogs_release_id, lk.searched_title) == ("matched", 9, "Fable")
    c2 = client(route)
    dg.lookup_track(c2, track("Lil' Louis", "Fable"))
    assert len(c2.session.gets) == 1


def test_lookups_from_before_the_matching_rules_are_due_again(tmp_path):
    storage = LocalStorage(tmp_path)
    old = dg.TrackLookup("A - B", "A", "B", "matched", "release_artist")  # no searched_title
    new = dg.TrackLookup("C - D", "C", "D", "no_match", searched_title="D")
    dg.write_part(storage, dg.PREFIX, "R", 1, [], [old, new], "tracks")
    assert list(dg.load_track_lookups(storage)["track_key"]) == ["C - D"]


def test_run_stops_cleanly_when_a_request_keeps_failing(tmp_path):
    import requests

    def route(params):
        raise requests.ConnectionError("down")

    storage = LocalStorage(tmp_path)
    cands = {t.key: t for t in (track("Skream", "Midnight"),)}
    m = dg.run(client(route), storage, cands, silver_run_id="S", run_id="R")
    assert m["written"] == 0 and "HTTPError" in m["stopped"]
