"""Pure parsers for 1001tracklists (src/scrapers/sites/onethousandone.py) on saved pages."""

import gzip
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from src.scrapers.models import tracklist_hash
from src.scrapers.sites import onethousandone as o

FIXTURES = Path(__file__).parent / "fixtures" / "scrapers"
SET_URL = (
    "/tracklist/1qp11qkk/"
    "channel-tres-boiler-room-x-mlb-starbase-las-vegas-united-states-2026-11-10.html"
)
WHEN = datetime(2026, 12, 6, tzinfo=UTC)


def _read(name: str, encoding: str = "utf-8") -> str:
    return gzip.open(FIXTURES / name, "rt", encoding=encoding).read()


@pytest.fixture(scope="module")
def parsed():
    ref = o.set_ref_from_url(SET_URL, "BoilerRoom")
    html = _read("1001tl_set_1qp11qkk.html.gz")
    return o.parse(html, ref, source_html_key="html/key.html.gz", fetched_at=WHEN, parsed_at=WHEN)


def test_set_row(parsed):
    s = parsed.set_row
    assert s.set_id == "1001tracklists:1qp11qkk"
    assert (s.site, s.platform, s.site_set_id) == ("1001tracklists", "BoilerRoom", "1qp11qkk")
    assert s.set_url.startswith("https://www.1001tracklists.com/tracklist/1qp11qkk/")
    assert s.dj_raw == "Channel Tres"
    assert s.dj_names == ["Channel Tres"]
    assert s.dj_urls == ["https://www.1001tracklists.com/artist/channel-tres/tracklists.html"]
    assert s.set_date == date(2026, 11, 10)
    assert s.event_raw == "x MLB StarBase Las Vegas, United States"
    assert s.genres_raw == ["Dance / Electro Pop", "Indie Dance"]
    assert s.duration_raw == "1 hour 1 minute 19 seconds"
    assert (s.track_count, s.ided_count) == (24, 23)
    assert (s.full_id_count, s.partial_id_count) == (0, 1)
    assert s.page_published_at == datetime(2026, 11, 26, 6, 49, 39, tzinfo=UTC)
    assert s.posted_by == "rwsantos"
    assert s.parser_version == o.PARSER_VERSION
    assert s.parse_warnings == []


def test_positions_are_one_to_n(parsed):
    assert [t.track_position for t in parsed.tracks] == list(range(1, 25))
    assert all(t.set_id == parsed.set_row.set_id for t in parsed.tracks)


def test_plain_track_with_label(parsed):
    t = parsed.tracks[0]
    assert t.track_number_raw == "01" and not t.is_played_with
    assert t.track_raw == "Crazy P - Like A Fool [WALK DON'T WALK]"
    assert (t.artist_raw, t.label_raw, t.genre_raw) == ("Crazy P", "WALK DON'T WALK", "Indie Dance")
    assert t.site_track_id == "k0x3hmp"
    assert (
        t.track_url == "https://www.1001tracklists.com/track/k0x3hmp/crazy-p-like-a-fool/index.html"
    )
    assert t.label_url.endswith("/label/8hj5v7h/walk-dont-walk-limited/index.html")
    assert t.id_status == "identified"


def test_remix_track(parsed):
    t = parsed.tracks[5]
    assert t.track_raw == "Rhyze - Free (Louie Vega Main Remix) [NURVOUS]"
    assert t.artist_names == ["Rhyze", "Louie Vega"]
    assert t.artist_roles == ["artist", "remixer"]
    assert t.remix_type_raw == "Main Remix"
    assert t.site_track_id == "g5g7z3x"
    assert t.track_url.endswith("/track/g5g7z3x/rhyze-free-louie-vega-main-remix/index.html")
    assert t.original_track_url.endswith("/track/h37xjnp/rhyze-free/index.html")


def test_featured_and_multiple_artists(parsed):
    ft = parsed.tracks[12]
    assert ft.artist_names == ["DJ Godfather", "DJ Deeon"]
    assert ft.artist_roles == ["artist", "featured"]
    duo = parsed.tracks[16]
    assert duo.artist_names == ["Jackie (IT)", "AVIV SAB"]
    assert duo.artist_roles == ["artist", "artist"]
    assert duo.original_track_url.endswith("/track/1dvf7nr5/prince-sexy-m.f./index.html")


def test_partial_id_and_unlinked_tracks(parsed):
    unreleased = parsed.tracks[14]
    assert unreleased.track_raw == "Channel Tres - ID"
    assert unreleased.id_status == "partial_id"
    assert unreleased.site_track_id is None
    # Identified, but the track has no page on the site.
    unlinked = parsed.tracks[1]
    assert (unlinked.id_status, unlinked.track_url) == ("identified", None)


def test_links(parsed):
    by_type = {link.link_type: link for link in parsed.links}
    assert by_type["youtube"].url == "https://www.youtube.com/watch?v=WhuSeEW4yFo"
    assert by_type["soundcloud"].url == "https://api.soundcloud.com/tracks/2444478894"
    assert by_type["short_link"].url == "https://1001.tl/1qp11qkk"


def test_parse_is_deterministic(parsed):
    ref = o.set_ref_from_url(SET_URL, "BoilerRoom")
    again = o.parse(
        _read("1001tl_set_1qp11qkk.html.gz"),
        ref,
        source_html_key="other",
        fetched_at=WHEN,
        parsed_at=WHEN,
    )
    assert again.tracks == parsed.tracks
    assert again.set_row.tracklist_hash == tracklist_hash(parsed.tracks)


def test_missing_page_parts_warn_not_fail():
    ref = o.set_ref_from_url(SET_URL, "BoilerRoom")
    result = o.parse("<html></html>", ref, source_html_key="k", fetched_at=WHEN, parsed_at=WHEN)
    assert result.tracks == []
    assert result.set_row.set_date == date(2026, 11, 10)  # from the URL
    assert {"no_playlist_metadata", "no_tracks", "date_from_url"} <= set(
        result.set_row.parse_warnings
    )


@pytest.fixture(scope="module")
def funk_tribu():
    """An older cached page (2024-10-03): "w/" rows, several "Artist - ID" rows, cue times."""
    ref = o.set_ref_from_url(
        "/tracklist/1v5fbbtk/funk-tribu-ghent-boiler-room-2024-10-03.html", "BoilerRoom"
    )
    # The legacy scraper saved its cache as cp1252 (Windows default), not UTF-8.
    html = _read("1001tl_set_1v5fbbtk.html.gz", encoding="cp1252")
    return o.parse(html, ref, source_html_key="k", fetched_at=WHEN, parsed_at=WHEN)


def test_played_with_rows(funk_tribu):
    tracks = funk_tribu.tracks
    assert len(tracks) == 17
    assert [t.track_position for t in tracks] == list(range(1, 18))
    w = tracks[1]
    assert (w.track_number_raw, w.is_played_with) == ("w/", True)
    assert w.track_raw.startswith("Funk Tribu & CAIVA - Keep Up")
    assert (w.site_track_id, w.id_status) == ("mjxfnzq5", "identified")
    assert not tracks[0].is_played_with


def test_older_page_ids_and_cues(funk_tribu):
    first = funk_tribu.tracks[0]
    assert (first.track_raw, first.id_status, first.cue_seconds) == (
        "Funk Tribu - ID",
        "partial_id",
        20,
    )
    assert funk_tribu.tracks[2].cue_seconds == 254
    s = funk_tribu.set_row
    # Older markup: div#pageTitle > h1 with /dj/ links.
    assert s.dj_raw == "Funk Tribu"
    assert s.dj_names == ["Funk Tribu"] and "/dj/" in s.dj_urls[0]
    assert s.event_raw == "Ghent, Boiler Room"
    assert s.set_date == date(2024, 10, 3)
    assert s.partial_id_count >= 3 and s.full_id_count == 0
    assert "ided_count_mismatch" not in s.parse_warnings


def _row(track_value_inner: str, name: str) -> str:
    """One track row in the site's markup (shape copied from cached pages)."""
    return (
        '<html><body><div class="tlpTog bItm tlpItem" data-id="1" data-trno="0">'
        '<span id="tlp0_tracknumber_value"> 01 </span>'
        '<div id="tlp0_content" itemprop="tracks" itemscope>'
        f'<meta itemprop="name" content="{name}">'
        f'<span class="trackValue notranslate">{track_value_inner}</span></div></div>'
        "</body></html>"
    )


@pytest.mark.parametrize(
    ("inner", "name", "status"),
    [
        # Unknown artist, known title (seen in a cached 2023 page).
        (
            '<span class="notranslate redTxt">ID</span><span> - </span>'
            '<span class="redTxt"><span>Feel Good</span></span>',
            "ID - Feel Good",
            "partial_id",
        ),
        # Fully unknown.
        (
            '<span class="notranslate redTxt">ID</span><span> - </span>'
            '<span class="redTxt notranslate">ID</span>',
            "ID - ID",
            "full_id",
        ),
    ],
)
def test_unknown_artist_rows(inner, name, status):
    ref = o.set_ref_from_url(SET_URL, "BoilerRoom")
    result = o.parse(_row(inner, name), ref, source_html_key="k", fetched_at=WHEN, parsed_at=WHEN)
    assert [t.id_status for t in result.tracks] == [status]


def test_index_page():
    entries = o.parse_index(_read("1001tl_index_boiler_room_p1.html.gz"), "BoilerRoom")
    assert len(entries) == 15
    first = entries[0]
    assert first.set_id == "1001tracklists:1qp11qkk"
    assert first.listing_set_date == date(2026, 11, 10)
    assert (first.listing_ided_count, first.listing_track_count) == (23, 24)
    assert first.has_youtube and first.has_soundcloud
    assert len({e.site_set_id for e in entries}) == 15


# Two entries from a /ajax/get_data.php response (2026-12-06), trimmed to the parsed parts.
AJAX_HTML = (
    '<div class="bItmH l bold">2025</div>'
    '<div class="bItm action oItm" data-id="2dy3sb0k" id="2dy3sb0k"><div class="bCont">'
    '<div class="bTitle"><a href="/tracklist/2dy3sb0k/oppidan-todd-edwards-boiler-room-'
    'edinburgh-united-kingdom-2025-11-28.html">Oppidan &amp; Todd Edwards @ Boiler Room '
    'Edinburgh, United Kingdom</a></div></div><div class="mediaRow iRow">'
    '<div title="tracklist date"><i class="fa fa-calendar"></i>2025-11-28</div>'
    '<div title="IDed tracks / total tracks"><i class="fa fa-check"></i>34/58</div></div></div>'
    '<div class="bItm action oItm" data-id="2d0q7751" id="2d0q7751"><div class="bCont">'
    '<div class="bTitle"><a href="/tracklist/2d0q7751/winson-teletech-festival-boiler-room-'
    'london-united-kingdom-2025-11-13.html">WINSON @ Teletech Festival, Boiler Room London, '
    'United Kingdom</a></div></div><div class="mediaRow iRow">'
    '<div title="tracklist date"><i class="fa fa-calendar"></i>2025-11-13</div>'
    '<div title="IDed tracks / total tracks"><i class="fa fa-check"></i>'
    '<span class="greenTxt">all</span>/24</div>'
    '<div><i title="with youtube video" class="fa fa-video-camera"></i></div></div></div>'
)


def test_ajax_index_page():
    # The live response (2026-12-06) is {"success": true, "data": "<html>"}.
    body = json.dumps({"success": True, "data": AJAX_HTML})
    entries = o.parse_index_ajax(body, "BoilerRoom")
    assert entries == o.parse_index_ajax(json.dumps(AJAX_HTML), "BoilerRoom")  # bare string
    assert [e.site_set_id for e in entries] == ["2dy3sb0k", "2d0q7751"]
    assert entries[0].set_title == "Oppidan & Todd Edwards @ Boiler Room Edinburgh, United Kingdom"
    assert (entries[0].listing_ided_count, entries[0].listing_track_count) == (34, 58)
    assert (entries[1].listing_ided_count, entries[1].listing_track_count) == (24, 24)  # "all"
    assert entries[1].has_youtube and not entries[1].has_soundcloud


def test_ajax_end_of_listing_and_failures():
    assert o.parse_index_ajax('{"success": true, "data": ""}', "BoilerRoom") == []
    with pytest.raises(ValueError):
        o.parse_index_ajax('{"success": false, "message": "error"}', "BoilerRoom")
    with pytest.raises(ValueError):
        o.parse_index_ajax("[1, 2]", "BoilerRoom")


def _listing_item(set_id: str, href: str) -> str:
    return (
        f'<div class="bItm action oItm" data-id="{set_id}"><div class="bTitle">'
        f'<a href="{href}">A set</a></div></div>'
    )


def test_index_skips_sets_with_unsafe_ids():
    """A set id names a storage key and a request URL: a page must not be able to choose either."""
    html = (
        _listing_item("good1", "/tracklist/good1/a-set-2026-01-01.html")
        + _listing_item("../../evil", "/tracklist/x/a-set-2026-01-01.html")
        + _listing_item("C:evil", "/tracklist/x/a-set-2026-01-01.html")
        + _listing_item("a/b", "/tracklist/x/a-set-2026-01-01.html")
    )
    assert [e.site_set_id for e in o.parse_index(html, "BoilerRoom")] == ["good1"]


@pytest.mark.parametrize(
    "url", ["/tracklist/a:b/x.html", "/tracklist/a.b/x.html", "/tracklist//x.html"]
)
def test_set_ref_from_url_rejects_unsafe_ids(url):
    with pytest.raises(ValueError):
        o.set_ref_from_url(url, "BoilerRoom")
