"""ryser.id adapter and weekly run, offline.

Fixtures are synthetic and written inline on purpose: real ryser.id tracklists must not be
committed to the repository (the site's terms; src/scrapers/sites/ryser.py).
"""

import json
from datetime import UTC, datetime

import pytest

from src.scrapers import ryser_run
from src.scrapers.bronze_store import BronzeStore
from src.scrapers.http import FetchResult
from src.scrapers.sites import ryser
from src.storage import LocalStorage

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SET_UUID = "11111111-2222-3333-4444-555555555555"
OTHER_UUID = "66666666-7777-8888-9999-000000000000"


def _summary(uuid, title, uploader, identified=2):
    return {
        "id": uuid,
        "url": f"https://ryser.id/s/{uuid}",
        "title": title,
        "uploader": uploader,
        "source_url": "https://www.youtube.com/watch?v=abcdefghijk",
        "duration_seconds": 3600,
        "identified_tracks": identified,
        "origin": "library",
        "finished_at": "2026-12-01T03:00:00.000Z",
    }


SEARCH = {
    "query": "boiler room",
    "sets": [
        _summary(SET_UUID, "Test DJ | Boiler Room: Nowhere", "Boiler Room"),
        _summary(OTHER_UUID, "Someone's mix", "Some Channel"),
    ],
}

SET = {
    **_summary(SET_UUID, "Test DJ | Boiler Room: Nowhere", "Boiler Room"),
    "tracks": [
        {
            "index": 3,
            "start_seconds": 600.5,
            "end_seconds": 800,
            "start": "10:00",
            "artist": "Artist B & Artist C",
            "title": "Second Song",
            "status": "matched",
            "bpm": 130,
            "key": "A min",
            "artist_url": "https://ryser.id/artists/artist-b",
            "track_url": "https://ryser.id/tracks/artist-b-second-song",
        },
        {
            "index": 0,
            "start_seconds": 0,
            "end_seconds": 300,
            "start": "0:00",
            "artist": "Artist A",
            "title": "First Song",
            "status": "matched",
            "bpm": 128,
            "key": None,
            "artist_url": "https://ryser.id/artists/artist-a",
            "track_url": "https://ryser.id/tracks/artist-a-first-song",
        },
    ],
}


def _parse(payload=SET):
    ref = ryser.set_ref_from_url(f"https://ryser.id/s/{SET_UUID}", "BoilerRoom")
    return ryser.parse(json.dumps(payload), ref, source_html_key="k", fetched_at=NOW, parsed_at=NOW)


# ------------------------------------------------------------------ discovery


def test_parse_search_keeps_matching_sets_only():
    entries = ryser.parse_search(json.dumps(SEARCH), ryser.SOURCES["BoilerRoom"])
    assert [e.site_set_id for e in entries] == [SET_UUID]
    entry = entries[0]
    assert entry.set_id == f"ryser:{SET_UUID}"
    assert entry.set_url == f"https://ryser.id/s/{SET_UUID}"  # public page, for attribution
    assert entry.has_youtube and entry.listing_ided_count == 2
    assert entry.listing_track_count is None


@pytest.mark.parametrize(
    ("platform", "title", "uploader", "expected"),
    [
        ("ADE", "DJ | Awakenings ADE 2026", "Awakenings", True),
        ("ADE", "DJ | Live from the Anjunadeep kitchen", "Anjunadeep", False),
        ("ADE", "Global DJ Broadcast | Amsterdam Dance Event 2026", "Markus Schulz", True),
        ("HOR", "Gerhardt | HÖR - December 3 / 2026", "HÖR BERLIN", True),
        ("HOR", "Some mix | HÖR - repost", "Another Channel", False),
        ("Mixmag", "DJ | Madrid | Burn Energy Tour x Mixmag", "Mixmag", True),
        ("Creamfields", "DJ Set – Creamfields: Steel Yard 2026 | @beatport", "Beatport", True),
        ("Awakenings", "DJ | Awakenings Festival 2026", "Awakenings", True),
    ],
)
def test_source_matching(platform, title, uploader, expected):
    assert ryser.SOURCES[platform].matches({"title": title, "uploader": uploader}) is expected


def test_client_allows_public_api_only():
    client = ryser.RyserClient()
    client._robots["https://ryser.id"] = _robots(["User-agent: *", "Disallow: /api/"])
    assert client.allowed("https://ryser.id/api/public/sets/x")
    assert not client.allowed("https://ryser.id/api/mcp")


def _robots(lines):
    from urllib.robotparser import RobotFileParser

    parser = RobotFileParser()
    parser.parse(lines)
    return parser


# ------------------------------------------------------------------ parse


def test_parse_set_rows():
    parsed = _parse()
    row = parsed.set_row
    assert row.set_id == f"ryser:{SET_UUID}"
    assert row.site == "ryser" and row.platform == "BoilerRoom"
    assert row.set_url == f"https://ryser.id/s/{SET_UUID}"
    assert row.dj_raw == "Test DJ"
    assert row.track_count == 2 and row.ided_count == 2
    assert row.set_date is None and row.posted_by == "library"
    assert row.page_published_at == datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
    assert row.parser_version == ryser.PARSER_VERSION

    first, second = parsed.tracks
    assert (first.track_position, first.cue_seconds, first.track_number_raw) == (1, 0, "0")
    assert first.track_text_raw == "Artist A - First Song"
    assert second.artist_names == ["Artist B & Artist C"]  # splitting is the clean job's work
    assert second.artist_urls == ["https://ryser.id/artists/artist-b"]
    assert second.site_track_id == "artist-b-second-song"
    assert all(t.id_status == "identified" for t in parsed.tracks)

    links = {lk.link_type: lk for lk in parsed.links}
    assert links["ryser"].url == f"https://ryser.id/s/{SET_UUID}"
    assert links["youtube"].media_id == "abcdefghijk"


def test_parse_drops_unmatched_rows_and_warns():
    payload = {**SET, "tracks": [*SET["tracks"], {"index": 5, "status": "unknown"}]}
    parsed = _parse(payload)
    assert len(parsed.tracks) == 2
    assert "unmatched_rows_dropped" in parsed.set_row.parse_warnings


def test_set_ref_from_api_url():
    ref = ryser.set_ref_from_url(f"https://ryser.id/api/public/sets/{SET_UUID}", "HOR")
    assert ref.set_url == f"https://ryser.id/s/{SET_UUID}"
    assert ryser.fetch_url(ref) == f"https://ryser.id/api/public/sets/{SET_UUID}"


# ------------------------------------------------------------------ weekly run


class FakeClient:
    def __init__(self):
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        body = SEARCH if "/search" in url else SET
        return FetchResult(url, NOW, 200, "ok", body=json.dumps(body).encode("utf-8"))


def test_weekly_run_commits_then_skips_known_sets(tmp_path):
    store = BronzeStore(LocalStorage(tmp_path))
    platform = ryser.get_platform("BoilerRoom")

    client = FakeClient()
    result = ryser_run.scrape(store, client, platform, now=lambda: NOW)
    assert result.committed, result.quality
    assert result.counts["fetched"] == 1 and result.counts["tracks"] == 2
    assert client.urls == [
        ryser.search_url("boiler room"),
        f"https://ryser.id/api/public/sets/{SET_UUID}",
    ]
    assert store.manifest(result.run)["attribution"] == ryser.ATTRIBUTION

    again = FakeClient()
    decisions, _ = ryser_run.plan_run(store, again, platform, now=lambda: NOW)
    assert [(d.action, d.reason) for d in decisions] == [("skip", "complete")]


# ------------------------------------------------------------------ DJ from title


@pytest.mark.parametrize(
    ("title", "uploader", "dj"),
    [
        ("Risa Taniguchi | Boiler Room: Tokyo", "Boiler Room", "Risa Taniguchi"),
        ("AEREA (Live) | Boiler Room: Berlin", "Boiler Room", "AEREA (Live)"),  # clean job's
        ("PURE - Cara Elizabeth | HÖR - December 1 / 2026", "HÖR BERLIN", "Cara Elizabeth"),
        ("Gerhardt | HÖR - December 3 / 2026", "HÖR BERLIN", "Gerhardt"),
        ("Eli Brown DJ Set – Creamfields: Steel Yard 2026 | @beatport", "Beatport", "Eli Brown"),
        ("D.O.D – Creamfields: Apex 2026 | @beatport", "Beatport", "D.O.D"),
        ("Tiësto - Live at Creamfields 2026 (Full Set)", "Tiësto", "Tiësto"),
        ("FISHER LIVE FROM CREAMFIELDS 2025", "FISHER", "FISHER"),
        ("Barry Can't Swim in the Mixmag Lab London", "Mixmag", "Barry Can't Swim"),
        ("Live from Rush Hour @ ADE - Adam Cooke - 23 Oct 2026", "Rush Hour", "Adam Cooke"),
        ("Global DJ Broadcast - ADE | Amsterdam Dance Event 2026", "Markus Schulz", None),
        ("Global DJ Broadcast Oct 15 2026 (ADE countdown)", "Markus Schulz", None),
        ("Someone's mix", "Some Channel", None),
    ],
)
def test_dj_from_title(title, uploader, dj):
    assert ryser.dj_from_title(title, uploader) == dj


def test_reparse_uses_stored_payloads(tmp_path):
    store = BronzeStore(LocalStorage(tmp_path))
    platform = ryser.get_platform("BoilerRoom")
    ryser_run.scrape(store, FakeClient(), platform, now=lambda: NOW)
    result = ryser_run.reparse(store, platform, now=lambda: NOW.replace(hour=13))
    assert result.committed and result.counts["parsed"] == 1
    assert result.counts["fetched"] == 0  # no requests


# ------------------------------------------------------------------ cleaning-step reader


def test_reader_dedupes_sets_listed_under_two_platforms(tmp_path):
    from src.utils.data_loading import load_bronze_sources

    store = BronzeStore(LocalStorage(tmp_path))
    for name in ("Awakenings", "ADE"):
        ryser_run.scrape(store, _AnyTitleClient(), ryser.get_platform(name), now=lambda: NOW)

    df, manifests = load_bronze_sources(
        [("ryser", "ADE"), ("ryser", "Awakenings"), ("ryser", "HOR")], root=tmp_path
    )
    assert len(manifests) == 2  # HOR has no runs and is skipped
    assert df["set_id"].nunique() == 1 and len(df) == 2  # one copy of the two tracks
    assert set(df["platform"]) == {"ADE"} and set(df["platforms"]) == {"ADE|Awakenings"}
    assert df["Date"].isna().all()  # ryser.id has no set date (kept null for now)
    assert list(df["Number"]) == [1, 2] and list(df["DJ"]) == ["Test DJ", "Test DJ"]


class _AnyTitleClient(FakeClient):
    """One set whose title matches both the ADE and the Awakenings sources."""

    def get(self, url):
        self.urls.append(url)
        title = "Test DJ | Awakenings ADE 2026"
        summary = _summary(SET_UUID, title, "Awakenings")
        body = {"sets": [summary]} if "/search" in url else {**SET, **summary}
        return FetchResult(url, NOW, 200, "ok", body=json.dumps(body).encode("utf-8"))


def test_reparse_becomes_the_current_view(tmp_path):
    store = BronzeStore(LocalStorage(tmp_path))
    platform = ryser.get_platform("BoilerRoom")
    fetched = NOW.replace(microsecond=123456)  # finer than the raw key's one-second stamp
    client = FakeClient()
    client.get = lambda url: FetchResult(
        url, fetched, 200, "ok", body=json.dumps(SEARCH if "/search" in url else SET).encode()
    )
    ryser_run.scrape(store, client, platform, now=lambda: NOW)
    result = ryser_run.reparse(store, platform, now=lambda: NOW.replace(hour=13))
    current = store.current_view("ryser", "BoilerRoom")["sets"]
    assert list(current["run_id"]) == [result.run.run_id]


UNSAFE_IDS = ["../../evil", "..\\\\evil", "C:evil", "a/b", "a.b", "a b", "x" * 65, ""]


@pytest.mark.parametrize("bad_id", [i for i in UNSAFE_IDS if i])
def test_parse_search_skips_unsafe_ids(bad_id):
    payload = {
        "sets": [_summary(bad_id, "Test DJ | Boiler Room: Nowhere", "Boiler Room"), *SEARCH["sets"]]
    }
    entries = ryser.parse_search(json.dumps(payload), ryser.SOURCES["BoilerRoom"])
    assert [e.site_set_id for e in entries] == [SET_UUID]


@pytest.mark.parametrize("bad_id", UNSAFE_IDS)
def test_bronze_store_refuses_unsafe_set_ids(tmp_path, bad_id):
    store = BronzeStore(LocalStorage(tmp_path))
    with pytest.raises(ValueError):
        store.put_html("ryser", bad_id, NOW, b"<html></html>")
    with pytest.raises(ValueError):
        store.html_keys("ryser", bad_id)
    assert not list(tmp_path.rglob("*"))  # nothing was written, inside the root or outside it
