# ruff: noqa: E501  (inline fixtures)
"""Set date join: matcher rules, references, YouTube client, and the run over bronze views."""

import json
from datetime import UTC, date, datetime

import pandas as pd
import pytest

from src.set_dates import match, references
from src.set_dates.__main__ import run
from src.set_dates.youtube import VideoInfo, YouTubeApiError, YouTubeClient, parse_videos

TRACKS = [f"Artist {i} - Song {i} (Original Mix)" for i in range(10)]


def _target(**kw):
    defaults = dict(
        set_id="brizm:t",
        site="brizm",
        platform="BoilerRoom",
        texts=["Ben UFO @ Boiler Room : London"],
    )
    return match.make_set_info(**{**defaults, **kw})


def _ref(set_id="1001tracklists:r", dj="Ben UFO", day=date(2019, 5, 1), **kw):
    return match.make_set_info(
        set_id=set_id,
        site="1001tracklists",
        platform="BoilerRoom",
        texts=[dj],
        dj=dj,
        set_date=day,
        **kw,
    )


# ------------------------------------------------------------------ normalising


def test_norm_and_track_key():
    assert match.norm("Sven Väth & Co.!") == "sven vath and co"
    assert match.norm(float("nan")) == ""
    assert match.track_key("Artist - Song Name (Original Mix) [LABEL]") == "song name"
    assert match.track_key("ID - ID") is None and match.track_key(None) is None


def test_dj_parts_split_b2b_and_drop_short_names():
    assert match.dj_parts("Ben UFO b2b Joy Orbison") == ["ben ufo", "joy orbison"]
    assert match.dj_parts("DJ & Floorplan") == ["floorplan"]


# ------------------------------------------------------------------ rules


def test_video_id_wins():
    result = match.match_set(_target(video_ids=["vid"]), [_ref(video_ids=["vid"], dj="Someone")])
    assert (result.method, result.confidence, result.set_date) == (
        "video_id",
        "high",
        date(2019, 5, 1),
    )


def test_dj_and_tracks():
    result = match.match_set(_target(tracks=TRACKS[:3]), [_ref(tracks=TRACKS[:5])])
    assert result.method == "dj_tracks" and result.track_overlap == 3
    assert result.ref_set_id == "1001tracklists:r"


def test_tracks_only_needs_enough_overlap():
    target = _target(texts=["Mystery Guest"], tracks=TRACKS[:6])
    assert match.match_set(target, [_ref(tracks=TRACKS[:6])]).method == "tracks_only"
    few = _target(texts=["Mystery Guest"], tracks=TRACKS[:3])
    assert match.match_set(few, [_ref(tracks=TRACKS[:3])]).method == "none"


def test_dj_only_is_low_and_needs_the_event_to_agree():
    result = match.match_set(_target(tracks=TRACKS[:3]), [_ref(tracks=TRACKS[5:])])
    assert (result.method, result.confidence) == ("dj_only", "low")
    # Too often another set by the same DJ: the date is a candidate only.
    assert result.set_date is None and result.candidate_date == date(2019, 5, 1)
    elsewhere = _ref(tracks=TRACKS[5:], event="x Teletech, Los Angeles")
    assert match.match_set(_target(tracks=TRACKS[:3]), [elsewhere]).method == "none"


def test_two_signature_tracks_by_the_same_dj_are_not_enough():
    target = _target(tracks=TRACKS[:2] + [f"X - Other {i}" for i in range(20)])
    ref = _ref(tracks=TRACKS[:2] + [f"Y - Else {i}" for i in range(20)])
    assert match.match_set(target, [ref]).method == "none"


def test_same_dj_twice_without_tracks_is_ambiguous():
    refs = [_ref("a", day=date(2018, 1, 1)), _ref("b", day=date(2020, 1, 1))]
    result = match.match_set(_target(), refs)
    assert result.method == "none" and result.note.startswith("ambiguous")


def test_tracks_break_the_tie_between_two_sets_by_the_same_dj():
    refs = [
        _ref("a", day=date(2018, 1, 1), tracks=TRACKS[:2]),
        _ref("b", day=date(2020, 1, 1), tracks=TRACKS[:6]),
    ]
    result = match.match_set(_target(tracks=TRACKS[:6]), refs)
    assert (result.method, result.ref_set_id) == ("dj_tracks", "b")


def test_youtube_upload_beats_dj_only_and_rules_out_later_references():
    target = _target(video_ids=["vid"])
    later = _ref(day=date(2023, 1, 1))
    result = match.match_set(target, [later], {"vid": date(2019, 6, 1)})
    assert (result.method, result.set_date) == ("youtube_upload", date(2019, 6, 1))
    assert result.youtube_published_at == date(2019, 6, 1)


def test_no_evidence():
    result = match.match_set(_target(texts=["Nobody"]), [_ref()])
    assert (result.method, result.set_date, result.confidence) == ("none", None, None)


# ------------------------------------------------------------------ references


def test_legacy_sets_and_merge_prefer_bronze():
    legacy = pd.DataFrame(
        {
            "DJ": ["Ben UFO", "Ben UFO", "Floorplan"],
            "Date": ["2019-05-01", "2019-05-01", "2017-01-01"],
            "TrackName": TRACKS[:3],
        }
    )
    sets = references.legacy_sets(legacy)
    assert [s.set_id for s in sets] == [
        "1001tracklists-legacy:Ben UFO|2019-05-01",
        "1001tracklists-legacy:Floorplan|2017-01-01",
    ]
    assert len(sets[0].track_keys) == 2
    merged = references.merge_references([_ref()], sets)
    assert [s.set_id for s in merged] == ["1001tracklists:r", sets[1].set_id]


# ------------------------------------------------------------------ YouTube


def test_parse_videos():
    body = {
        "items": [{"id": "abc", "snippet": {"publishedAt": "2019-06-01T10:00:00Z", "title": "T"}}]
    }
    info = parse_videos(body)["abc"]
    assert info.published_at == datetime(2019, 6, 1, 10, tzinfo=UTC) and info.title == "T"


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, status=200):
        self.status, self.calls = status, []

    def get(self, url, params, timeout):
        self.calls.append(params)
        ids = params["id"].split(",")
        if self.status != 200:
            return FakeResponse(self.status, {"error": {"errors": [{"reason": "keyInvalid"}]}})
        items = [
            {"id": i, "snippet": {"publishedAt": "2020-01-01T00:00:00Z"}}
            for i in ids
            if i != "gone"
        ]
        return FakeResponse(200, {"items": items})


def test_client_batches_caches_and_never_stores_the_key(tmp_path):
    cache = tmp_path / "videos.json"
    session = FakeSession()
    client = YouTubeClient("SECRET", cache_path=cache, session=session, sleep=lambda s: None)
    ids = [f"v{i:02d}" for i in range(60)] + ["gone"]
    found = client.videos(ids)
    assert len(session.calls) == 2  # 50 ids per call
    assert found["gone"] is None and found["v00"].published_at.year == 2020
    assert "SECRET" not in cache.read_text()

    again = YouTubeClient(None, cache_path=cache, session=FakeSession())
    assert again.videos(ids)["v59"].published_at.year == 2020 and again.calls == 0


def test_client_without_key_answers_from_cache_only(tmp_path):
    client = YouTubeClient(None, cache_path=tmp_path / "v.json", session=FakeSession())
    assert client.videos(["abc"]) == {} and client.calls == 0


def test_client_error_keeps_only_the_reason():
    client = YouTubeClient("SECRET", session=FakeSession(status=400))
    with pytest.raises(YouTubeApiError, match="keyInvalid") as err:
        client.videos(["abc"])
    assert "SECRET" not in str(err.value)


# ------------------------------------------------------------------ run


def _view(site, set_id, title, dj, tracks, video, set_date=None, event=None):
    sets = pd.DataFrame(
        [
            dict(
                set_id=set_id, site=site, platform="BoilerRoom", set_title_raw=title, dj_raw=dj,
                dj_names=[dj], event_raw=event, set_date=set_date,
            )
        ]
    )  # fmt: skip
    links = pd.DataFrame([dict(set_id=set_id, link_type="youtube", media_id=video)])
    tl = pd.DataFrame([dict(set_id=set_id, track_text_raw=t) for t in tracks])
    return {"sets": sets, "set_links": links, "tracklists": tl}


class FakeStore:
    def __init__(self, views):
        self.views = views

    def current_view(self, site, platform):
        empty = {"sets": pd.DataFrame(), "set_links": pd.DataFrame(), "tracklists": pd.DataFrame()}
        return self.views.get((site, platform), empty)


def test_run_over_bronze_views(tmp_path):
    store = FakeStore(
        {
            ("brizm", "BoilerRoom"): _view("brizm", "brizm:x", "Ben UFO", "Ben UFO", TRACKS[:4], "vid"),
            ("1001tracklists", "BoilerRoom"): _view(
                "1001tracklists", "1001tracklists:r", "Ben UFO @ Boiler Room", "Ben UFO",
                TRACKS[:4], "vid", set_date=date(2019, 5, 1),
            ),
        }
    )  # fmt: skip
    cache = tmp_path / "v.json"
    cache.write_text(json.dumps({}))
    df, summary = run(
        store, "brizm", ["BoilerRoom"], legacy=None, youtube=YouTubeClient(None, cache_path=cache)
    )
    assert df["method"].tolist() == ["video_id"]
    assert summary["dated"] == 1
    assert summary["fuzzyCheckOnVideoIdMatches"] == {"fuzzy_agreed": 1}


def test_video_info_is_frozen():
    info = VideoInfo("a", None, None, None)
    with pytest.raises(AttributeError):
        info.title = "x"
