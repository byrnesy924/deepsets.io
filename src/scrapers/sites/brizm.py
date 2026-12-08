"""Brizm adapter: machine-identified DJ set tracklists from brizm.dev's "Track ID" hubs.

Brizm (https://brizm.dev/trackid/sets/) analyses the audio of YouTube DJ sets and lists the
tracks it recognises, with BPM and key (docs/web_scraper_design.md, "Brizm"). It covers ten
platform hubs; this adapter is set up for Boiler Room, Mixmag and Awakenings.

Markup observed 2026-12-06:
- **Hub pages** ``/trackid/sets/<hub>/`` then ``/page/<n>/``: 100 cards each, ordered by search
  popularity (not date), so discovery always walks every page (a handful per hub). A card is
  ``a.sets-card[data-platform][data-tracks]`` with ``span.sets-card-dj`` and
  ``span.sets-card-event``; the next page is a ``/page/<n+1>/`` link.
- **Set pages** ``/trackid/sets/<slug>/``: ``h1`` (the DJ part, as Brizm shows it),
  ``p.set-hero-sub`` (the event), one ``div.set-track`` per track in order, including
  ``div.set-track-unid`` rows ("Unidentified Track"), each with ``span.set-track-pos``,
  ``span.set-track-artist``, ``span.set-track-title``, a ``data-seek`` cue in seconds and store
  links (Beatport, Apple Music). ``script#set-track-data`` holds the identified rows as JSON
  (``p`` position, ``a`` artist, ``t`` title, ``s`` cue, ``bpm``, ``key``, ``camelot``,
  ``year``, ``album``); JSON-LD has a ``MusicPlaylist`` (``numTracks``) and a ``VideoObject``
  (``uploadDate``: when Brizm added the set, ``embedUrl``: the YouTube video).
- **No performance date** anywhere. ``set_date`` stays null, so Brizm rows are not usable
  downstream until they are joined to dated sets (the design doc's "set date join" plan).
- BPM, key, Camelot key, year and album are not in the bronze contract yet; they stay in the
  stored raw HTML and a reparse adds them once the contract has columns for them.

Terms (https://brizm.dev/terms/, checked 2026-12-06): no overloading the service with automated
requests, no redistributing its output as a competing service. ``robots.txt`` allows
``/trackid/`` and sets no crawl delay; we still wait 8-12 s between requests. Bronze stays in
private storage, rows carry ``site = "brizm"``, and ``ATTRIBUTION`` goes wherever the data is
shown.

``discover`` and ``parse`` are separate and ``parse`` is pure (no network, no clock, no file
system), so stored pages can be re-parsed after a fix.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from src.scrapers.models import (
    BRONZE_SCHEMA_VERSION,
    IndexEntry,
    ParsedSet,
    Platform,
    SetLinkRow,
    SetRef,
    SetRow,
    TrackRow,
    make_set_id,
    tracklist_hash,
)

SITE = "brizm"
BASE_URL = "https://brizm.dev"
PARSER_VERSION = f"{SITE}@1"  # bump whenever the parser's output can change
ATTRIBUTION = "Tracklists identified by Brizm (https://brizm.dev/trackid/)"
MAX_PAGES = 100  # safety stop for one hub's listing
UNIDENTIFIED = "ID - ID"  # how an unidentified row is written, as on 1001tracklists

_WS = re.compile(r"\s+")
_SET_SLUG = re.compile(r"/trackid/sets/([a-z0-9-]+)/?$")
_YOUTUBE_ID = re.compile(r"youtube\.com/embed/([A-Za-z0-9_-]{11})")
_AFFILIATE_PARAMS = {"a_aid", "uo", "at", "ct"}


class DiscoveryError(RuntimeError):
    pass


# ------------------------------------------------------------------ platforms (config)


def hub_url(hub: str, page: int = 1) -> str:
    base = f"{BASE_URL}/trackid/sets/{hub}/"
    return base if page == 1 else f"{base}page/{page}/"


# platform name -> (hub slug, the cards' data-platform value)
HUBS: dict[str, tuple[str, str]] = {
    "BoilerRoom": ("boiler-room", "boiler_room"),
    "Mixmag": ("mixmag", "mixmag"),
    "Awakenings": ("awakenings", "awakenings"),
    # Not set up yet (2026-12-06): cercle, anjunadeep, insomniac, keep-hush, afterlife,
    # tomorrowland, youtube. Adding one is one entry here.
}

PLATFORMS = [
    Platform(site=SITE, platform=name, source_id=hub, index_url=hub_url(hub))
    for name, (hub, _) in HUBS.items()
]


def get_platform(name: str) -> Platform:
    for platform in PLATFORMS:
        if platform.platform.lower() == name.lower():
            return platform
    known = ", ".join(p.platform for p in PLATFORMS)
    raise ValueError(f"Unknown Brizm platform {name!r}; known: {known}")


# ------------------------------------------------------------------ helpers


def _text(node: Tag | None) -> str | None:
    if node is None:
        return None
    text = _WS.sub(" ", node.get_text()).strip()
    return text or None


def _int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _timestamp(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _slug(url: str) -> str | None:
    match = _SET_SLUG.search(urlsplit(url).path)
    return match.group(1) if match else None


def set_url(slug: str) -> str:
    return f"{BASE_URL}/trackid/sets/{slug}/"


def set_ref_from_url(url: str, platform: str) -> SetRef:
    slug = _slug(url)
    if slug is None:
        raise ValueError(f"Not a Brizm set url: {url}")
    return SetRef(SITE, platform, slug, set_url(slug))


def _clean_store_url(url: str) -> str:
    """A store link without its affiliate / tracking parameters."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in _AFFILIATE_PARAMS]
    return urlunsplit(parts._replace(query=urlencode(query)))


# ------------------------------------------------------------------ listing pages


def parse_index(html: str, platform: str) -> list[IndexEntry]:
    """Set cards on one hub page, in page order. Cards from another platform are left out."""
    soup = BeautifulSoup(html, "html.parser")
    card_platform = HUBS[platform][1]
    entries = []
    for card in soup.select("a.sets-card[href]"):
        if card.get("data-platform") != card_platform:
            continue
        slug = _slug(str(card["href"]))
        if slug is None:
            continue
        dj = _text(card.select_one(".sets-card-dj"))
        event = _text(card.select_one(".sets-card-event"))
        thumb = card.select_one("img[src]")
        entries.append(
            IndexEntry(
                site=SITE,
                platform=platform,
                site_set_id=slug,
                set_url=set_url(slug),
                set_title=" @ ".join(t for t in (dj, event) if t),
                listing_set_date=None,  # Brizm shows no performance date
                # Both None: the card has a track count but no identified count, and comparing
                # a partial pair would flag every set as "listing changed" on every run.
                listing_ided_count=None,
                listing_track_count=None,
                has_youtube=bool(thumb and "ytimg.com" in str(thumb["src"])),
                has_soundcloud=False,
            )
        )
    return entries


def next_page_url(html: str, hub: str, page: int) -> str | None:
    """The next hub page if this page links to it."""
    nxt = f"/trackid/sets/{hub}/page/{page + 1}/"
    return urljoin(BASE_URL, nxt) if f'href="{nxt}"' in html else None


def discover(
    client,
    platform: Platform,
    *,
    known_ids: set[str] | frozenset[str] = frozenset(),
    max_pages: int = MAX_PAGES,
) -> list[IndexEntry]:
    """Every set on the platform's hub. Hubs are ordered by popularity, not date, so there is
    no "stop at known sets" shortcut: every page is read (about one per 100 sets).
    ``known_ids`` is accepted for the same signature as the other adapters."""
    del known_ids
    hub = platform.source_id
    entries: dict[str, IndexEntry] = {}
    url, page = platform.index_url, 1
    while url and page <= max_pages:
        result = client.get(url)
        if not result.ok:
            raise DiscoveryError(f"hub page {page}: {result.outcome} ({result.http_status})")
        html = result.body.decode("utf-8", "replace")
        found = [e for e in parse_index(html, platform.platform) if e.site_set_id not in entries]
        if page == 1 and not found:
            raise DiscoveryError("hub page has no sets; the markup may have changed")
        if not found:
            break
        entries.update((e.site_set_id, e) for e in found)
        url, page = next_page_url(html, hub, page), page + 1
    return list(entries.values())


# ------------------------------------------------------------------ set pages


def _json_ld(soup: BeautifulSoup) -> dict[str, dict]:
    """JSON-LD nodes by ``@type`` (MusicPlaylist, VideoObject, BreadcrumbList)."""
    nodes: dict[str, dict] = {}
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        for node in data.get("@graph", [data]) if isinstance(data, dict) else []:
            if isinstance(node, dict) and node.get("@type"):
                nodes.setdefault(str(node["@type"]), node)
    return nodes


def _track_data(soup: BeautifulSoup) -> dict[int, dict]:
    """``script#set-track-data``: identified rows by position."""
    script = soup.find("script", id="set-track-data")
    try:
        rows = json.loads(script.string or "[]") if script else []
    except ValueError:
        return {}
    return {pos: r for r in rows if isinstance(r, dict) and (pos := _int(r.get("p"))) is not None}


def _track_row(
    set_id: str, position: int, number_raw: str | None, cue: int | None, artist, title, store
) -> TrackRow:
    identified = bool(artist or title)
    if identified:
        text = f"{artist} - {title}" if artist and title else (title or artist)
    else:
        text = UNIDENTIFIED
    return TrackRow(
        set_id=set_id,
        track_position=position,
        track_number_raw=number_raw,
        is_played_with=False,
        cue_seconds=cue,
        site_row_id=number_raw,
        site_track_id=None,  # Brizm has no track pages
        track_text_raw=text,
        label_raw=None,
        track_raw=text,
        name_raw=text,  # "Artist - Title", as the legacy TrackName column
        artist_raw=artist if identified else "ID",
        genre_raw=None,
        duration_raw=None,
        track_url=store,  # first store link (Beatport, else Apple Music), tracking removed
        label_url=None,
        original_track_url=None,
        # One entry: Brizm gives the credit as one string ("A & B"); splitting it is the clean
        # job's work, as for the other sites.
        artist_names=[artist] if artist else [],
        artist_urls=[""] if artist else [],
        artist_roles=["artist"] if artist else [],
        remix_type_raw=None,
        id_status="identified" if identified else "full_id",
        site_ided_flag=identified,
    )


def _visible_tracks(soup: BeautifulSoup, set_id: str, data: dict[int, dict]) -> list[TrackRow]:
    rows = soup.select("div.set-tracklist > div.set-track")
    tracks = []
    for position, row in enumerate(rows, start=1):
        number_raw = _text(row.select_one(".set-track-pos"))
        unidentified = "set-track-unid" in (row.get("class") or [])
        seek = row.select_one("[data-seek]")
        cue = _int(seek["data-seek"]) if seek else None
        artist = title = None
        if not unidentified:
            json_row = data.get(_int(number_raw) or -1, {})
            # The JSON holds the exact strings; the visible text is the fallback.
            artist = (json_row.get("a") or "").strip() or _text(row.select_one(".set-track-artist"))
            title = (json_row.get("t") or "").strip() or _text(row.select_one(".set-track-title"))
            if cue is None:
                cue = _int(json_row.get("s"))
        store = row.select_one("a.set-store-link[href]")
        store_url = _clean_store_url(str(store["href"])) if store else None
        tracks.append(_track_row(set_id, position, number_raw, cue, artist, title, store_url))
    return tracks


def _json_tracks(set_id: str, data: dict[int, dict], total: int | None) -> list[TrackRow]:
    """Fallback when the visible list is missing: identified rows from the JSON, with the gaps
    (unidentified tracks) filled in up to ``numTracks``."""
    last = max([*data, total or 0])
    return [
        _track_row(
            set_id,
            pos,
            str(pos),
            _int(data[pos].get("s")) if pos in data else None,
            (data.get(pos, {}).get("a") or "").strip() or None,
            (data.get(pos, {}).get("t") or "").strip() or None,
            None,
        )
        for pos in range(1, last + 1)
    ]


def parse(
    html: str,
    ref: SetRef,
    *,
    source_html_key: str,
    fetched_at: datetime,
    parsed_at: datetime,
) -> ParsedSet:
    """Parse one set page into its ``sets``, ``set_links`` and ``tracklists`` rows. Pure."""
    soup = BeautifulSoup(html, "html.parser")
    set_id = make_set_id(SITE, ref.site_set_id)
    warnings: list[str] = ["no_set_date"]  # Brizm has none; see the module docstring

    canonical = soup.find("link", rel="canonical")
    if canonical is not None and _slug(str(canonical.get("href", ""))) != ref.site_set_id:
        warnings.append("set_id_mismatch")

    ld = _json_ld(soup)
    playlist, video = ld.get("MusicPlaylist", {}), ld.get("VideoObject", {})
    data = _track_data(soup)
    total = _int(playlist.get("numTracks"))

    tracks = _visible_tracks(soup, set_id, data)
    if not tracks and data:
        tracks = _json_tracks(set_id, data, total)
        warnings.append("tracks_from_json")
    if not tracks:
        warnings.append("no_tracks")
    if total is not None and total != len(tracks):
        warnings.append("track_count_mismatch")
    shown_ided = {_int(t.track_number_raw) for t in tracks if t.id_status == "identified"}
    if data and shown_ided != set(data):
        warnings.append("track_data_mismatch")

    dj = _text(soup.find("h1"))
    event = _text(soup.select_one("p.set-hero-sub"))
    if dj is None:
        warnings.append("no_title_heading")
    title = (playlist.get("name") or "").strip().removesuffix("@").strip()
    title = title or " @ ".join(t for t in (dj, event) if t)

    links = [SetLinkRow(set_id, "brizm", ref.site_set_id, ref.set_url)]
    player = soup.find(attrs={"data-video-id": True})
    video_id = str(player["data-video-id"]) if player else None
    if not video_id:
        match = _YOUTUBE_ID.search(video.get("embedUrl") or "")
        video_id = match.group(1) if match else None
    if video_id:
        url = f"https://www.youtube.com/watch?v={video_id}"
        links.append(SetLinkRow(set_id, "youtube", video_id, url))
    else:
        warnings.append("no_youtube_link")

    timeline = soup.find(attrs={"data-duration": True})
    identified = sum(t.id_status == "identified" for t in tracks)
    set_row = SetRow(
        set_id=set_id,
        site=SITE,
        platform=ref.platform,
        site_set_id=ref.site_set_id,
        set_url=ref.set_url,
        set_title_raw=title,
        dj_raw=dj,  # Brizm's own DJ field; for some sets it is the whole video title
        dj_names=[dj] if dj else [],
        dj_urls=[],
        set_date_raw=None,
        set_date=None,
        event_raw=event,
        genres_raw=[],  # genres are only on the hub cards
        duration_raw=str(timeline["data-duration"]) if timeline else None,  # seconds
        track_count=len(tracks),
        ided_count=identified,
        full_id_count=len(tracks) - identified,
        partial_id_count=0,
        tracklist_hash=tracklist_hash(tracks),
        page_published_at=_timestamp(video.get("uploadDate")),  # when Brizm added the set
        page_modified_at=None,
        posted_by=None,
        source_html_key=source_html_key,
        fetched_at=fetched_at,
        parsed_at=parsed_at,
        parser_version=PARSER_VERSION,
        bronze_schema_version=BRONZE_SCHEMA_VERSION,
        parse_warnings=warnings,
    )
    return ParsedSet(set_row=set_row, links=links, tracks=tracks)


__all__ = [
    "ATTRIBUTION",
    "HUBS",
    "PARSER_VERSION",
    "PLATFORMS",
    "SITE",
    "DiscoveryError",
    "discover",
    "get_platform",
    "hub_url",
    "parse",
    "parse_index",
    "set_ref_from_url",
]
