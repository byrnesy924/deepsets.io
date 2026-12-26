# ruff: noqa: E501  (inline HTML fixtures)
"""Brizm adapter and run, offline.

Fixtures are synthetic and written inline on purpose: real Brizm tracklists must not be
committed to the repository (the site's terms; src/scrapers/sites/brizm.py). The markup copies
the structure observed on brizm.dev on 2026-12-06.
"""

import json
from datetime import UTC, datetime

from src.scrapers import brizm_run
from src.scrapers.bronze_store import BronzeStore
from src.scrapers.http import FetchResult
from src.scrapers.sites import brizm
from src.storage import LocalStorage

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SLUG = "test-dj-boiler-room-nowhere-tracklist"
OTHER = "someone-else-boiler-room-tracklist"


def _card(slug, dj, event="", platform="boiler_room"):
    return f"""
    <div class="sets-card-wrap">
      <a href="/trackid/sets/{slug}/" class="sets-card" data-platform="{platform}"
         data-score="70.1" data-search-volume="100" data-tracks="3"
         data-date="2026-10-02T21:28:00Z">
        <div class="sets-card-thumb"><img src="https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg"></div>
        <div class="sets-card-body">
          <span class="sets-card-dj">{dj}</span>
          <span class="sets-card-event">{event}</span>
        </div>
      </a>
    </div>"""


def _hub(cards, next_page=None):
    nxt = f'<a href="/trackid/sets/boiler-room/page/{next_page}/">Next</a>' if next_page else ""
    return f"<html><body>{''.join(cards)}{nxt}</body></html>"


HUB_1 = _hub(
    [
        _card(SLUG, "Test DJ", "Boiler Room : Nowhere"),
        _card("a-mixmag-set-tracklist", "Mixmag DJ", platform="mixmag"),
    ],
    next_page=2,
)
HUB_2 = _hub([_card(OTHER, "Someone Else")])

TRACK_DATA = [
    {"p": 1, "a": "Artist A", "t": "First Song", "bpm": 125, "key": "Cm", "camelot": "5A",
     "s": 30, "year": "", "album": ""},
    {"p": 3, "a": "Artist B & Artist C", "t": "Third Song (Remix)", "bpm": 126, "key": "D",
     "camelot": "10B", "s": 600, "year": "2014", "album": "An EP"},
]  # fmt: skip

LD = {
    "@context": "https://schema.org",
    "@graph": [
        {
            "@type": "MusicPlaylist",
            "name": "Test DJ @ Boiler Room : Nowhere",
            "numTracks": 3,
            "url": f"https://brizm.dev/trackid/sets/{SLUG}",
        },
        {
            "@type": "VideoObject",
            "uploadDate": "2026-10-02T21:28:00Z",
            "embedUrl": "https://www.youtube.com/embed/abcdefghijk",
        },
    ],
}


def _row(pos, artist=None, title=None, seek=None, store=None):
    if artist is None:
        return f"""
        <div class="set-track set-track-unid"><div class="set-track-gutter">
          <span class="set-track-pos">{pos}</span></div>
          <div class="set-track-info"><em class="set-track-unid-label">Unidentified Track</em></div>
        </div>"""
    link = (
        f'<a href="{store}" class="set-store-link set-store-link--beatport">b</a>' if store else ""
    )
    return f"""
    <div class="set-track"><div class="set-track-gutter"><span class="set-track-pos">{pos}</span></div>
      <div class="set-track-info"><div class="set-track-row-top"><span class="set-track-name">
        <span class="set-track-artist">{artist}</span> <span class="set-track-sep">—</span>
        <span class="set-track-title">{title}</span></span>
        <button class="set-pill set-pill-time" data-seek="{seek}">▶</button></div>
        <div class="set-track-row-bottom"><div class="set-store-links">{link}</div></div>
      </div></div>"""


def _set_page(rows=None, track_data=TRACK_DATA, ld=LD):
    if rows is None:
        rows = [
            _row(1, "Artist A", "First Song", 30,
                 "https://www.beatport.com/track/first-song/123?a_aid=abc"),
            _row(2),
            _row(3, "Artist B &amp; Artist C", "Third Song (Remix)", 600),
        ]  # fmt: skip
    return f"""<html><head>
    <link rel="canonical" href="https://brizm.dev/trackid/sets/{SLUG}/">
    <script type="application/ld+json">{json.dumps(ld)}</script></head><body>
    <section class="set-hero"><h1>Test DJ</h1><p class="set-hero-sub">Boiler Room : Nowhere</p></section>
    <div id="yt-player" data-video-id="abcdefghijk"></div>
    <div class="set-timeline" id="set-timeline" data-duration="5445"></div>
    <div class="set-tracklist">{"".join(rows)}</div>
    <script id="set-track-data" type="application/json">{json.dumps(track_data)}</script>
    </body></html>"""


def _parse(html=None):
    ref = brizm.set_ref_from_url(f"https://brizm.dev/trackid/sets/{SLUG}/", "BoilerRoom")
    return brizm.parse(html or _set_page(), ref, source_html_key="k", fetched_at=NOW, parsed_at=NOW)


# ------------------------------------------------------------------ discovery


def test_parse_index_keeps_the_hubs_platform_only():
    entries = brizm.parse_index(HUB_1, "BoilerRoom")
    assert [e.site_set_id for e in entries] == [SLUG]
    entry = entries[0]
    assert entry.set_id == f"brizm:{SLUG}"
    assert entry.set_url == f"https://brizm.dev/trackid/sets/{SLUG}/"
    assert entry.set_title == "Test DJ @ Boiler Room : Nowhere"
    assert entry.has_youtube
    # No partial listing counts: they would flag every set as "listing changed".
    assert entry.listing_ided_count is None and entry.listing_track_count is None


class FakeClient:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        body = self.pages[url]
        return FetchResult(url, NOW, 200, "ok", body=body.encode("utf-8"))


def _site_pages():
    return {
        brizm.hub_url("boiler-room"): HUB_1,
        brizm.hub_url("boiler-room", 2): HUB_2,
        brizm.set_url(SLUG): _set_page(),
        brizm.set_url(OTHER): _set_page(),
    }


def test_discover_walks_every_hub_page():
    client = FakeClient(_site_pages())
    entries = brizm.discover(client, brizm.get_platform("BoilerRoom"))
    assert [e.site_set_id for e in entries] == [SLUG, OTHER]
    assert client.urls == [brizm.hub_url("boiler-room"), brizm.hub_url("boiler-room", 2)]


def test_platforms_are_config():
    assert [p.platform for p in brizm.PLATFORMS] == ["BoilerRoom", "Mixmag", "Awakenings"]
    assert brizm.get_platform("mixmag").index_url == "https://brizm.dev/trackid/sets/mixmag/"


# ------------------------------------------------------------------ parse


def test_parse_set_row():
    row = _parse().set_row
    assert row.set_id == f"brizm:{SLUG}" and row.site == "brizm"
    assert row.set_title_raw == "Test DJ @ Boiler Room : Nowhere"
    assert row.dj_raw == "Test DJ" and row.event_raw == "Boiler Room : Nowhere"
    assert row.set_date is None and "no_set_date" in row.parse_warnings
    assert row.page_published_at == datetime(2026, 10, 2, 21, 28, tzinfo=UTC)
    assert row.duration_raw == "5445"
    assert (row.track_count, row.ided_count, row.full_id_count) == (3, 2, 1)
    assert row.parse_warnings == ["no_set_date"]
    assert row.parser_version == brizm.PARSER_VERSION


def test_parse_tracks_keep_unidentified_rows_in_place():
    first, gap, third = _parse().tracks
    assert [t.track_position for t in (first, gap, third)] == [1, 2, 3]
    assert first.track_text_raw == "Artist A - First Song" == first.name_raw
    assert first.artist_raw == "Artist A" and first.cue_seconds == 30
    assert first.track_url == "https://www.beatport.com/track/first-song/123"  # affiliate removed
    assert (gap.id_status, gap.track_raw, gap.artist_raw) == ("full_id", "ID - ID", "ID")
    assert not gap.site_ided_flag
    assert third.artist_names == ["Artist B & Artist C"]  # splitting is the clean job's work
    assert third.track_number_raw == "3"


def test_parse_links():
    links = {lk.link_type: lk for lk in _parse().links}
    assert links["brizm"].url == f"https://brizm.dev/trackid/sets/{SLUG}/"
    assert links["youtube"].media_id == "abcdefghijk"


def test_parse_falls_back_to_json_and_fills_gaps():
    parsed = _parse(_set_page(rows=[]))
    assert [t.id_status for t in parsed.tracks] == ["identified", "full_id", "identified"]
    assert "tracks_from_json" in parsed.set_row.parse_warnings


def test_parse_warns_on_count_mismatch():
    ld = {"@graph": [{**LD["@graph"][0], "numTracks": 5}, LD["@graph"][1]]}
    assert "track_count_mismatch" in _parse(_set_page(ld=ld)).set_row.parse_warnings


def test_parse_page_without_tracks():
    parsed = _parse("<html><body><h1>Nothing</h1></body></html>")
    assert parsed.tracks == [] and "no_tracks" in parsed.set_row.parse_warnings


# ------------------------------------------------------------------ run


def test_run_commits_then_skips_known_sets(tmp_path):
    store = BronzeStore(LocalStorage(tmp_path))
    platform = brizm.get_platform("BoilerRoom")

    client = FakeClient(_site_pages())
    result = brizm_run.scrape(store, client, platform, now=lambda: NOW)
    assert result.committed, result.quality
    assert result.counts["fetched"] == 2 and result.counts["tracks"] == 6
    manifest = store.manifest(result.run)
    assert manifest["attribution"] == brizm.ATTRIBUTION
    assert manifest["limitations"] == brizm_run.LIMITATIONS

    again = FakeClient(_site_pages())
    decisions, _ = brizm_run.plan_run(store, again, platform, now=lambda: NOW)
    # No set date and one open ID: fetched once, then frozen (Brizm rarely re-analyses).
    assert {(d.action, d.reason) for d in decisions} == {("skip", "frozen")}
    assert len(again.urls) == 2  # hub pages only


def test_run_stops_after_pages_without_tracklists(tmp_path):
    store = BronzeStore(LocalStorage(tmp_path))
    slugs = [f"set-{i}-tracklist" for i in range(7)]
    pages = {brizm.hub_url("boiler-room"): _hub([_card(s, s) for s in slugs])}
    pages.update({brizm.set_url(s): "<html><body>Please wait</body></html>" for s in slugs})
    client = FakeClient(pages)
    result = brizm_run.scrape(store, client, brizm.get_platform("BoilerRoom"), now=lambda: NOW)
    assert not result.committed
    assert len(client.urls) == 1 + brizm_run.MAX_CONSECUTIVE_EMPTY
