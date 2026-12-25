"""1001tracklists adapter: pure parsers for listing pages and set pages.

Markup observed 2026-12-06 (docs/web_scraper_design.md, "1001tracklists: what the site looks
like"). Everything here is pure: no network, no clock, no file system. Network code lives in
``discover`` / ``fetch`` (stage 3).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from src.scrapers.models import (
    BRONZE_SCHEMA_VERSION,
    IdStatus,
    IndexEntry,
    ParsedSet,
    SetLinkRow,
    SetRef,
    SetRow,
    TrackRow,
    is_safe_site_set_id,
    make_set_id,
    tracklist_hash,
)

logger = logging.getLogger(__name__)

SITE = "1001tracklists"
BASE_URL = "https://www.1001tracklists.com"
PARSER_VERSION = f"{SITE}@4"  # bump whenever the parser's output can change

_WS = re.compile(r"\s+")
_ISO_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_IDED = re.compile(r"(\d+|all)\s*/\s*(\d+)", re.IGNORECASE)
_SET_ID_IN_URL = re.compile(r"/tracklist/([A-Za-z0-9_-]+)/")  # same alphabet as is_safe_site_set_id
_FULL_ID = re.compile(r"^ID\s+-\s+ID\b", re.IGNORECASE)
_MEDIA_TAB = re.compile(r"mediaTab(\d+)")
_MEDIA_ITEM = re.compile(r"^mediaItem(.+)$")
_SOUNDCLOUD_TRACK = re.compile(r"api\.soundcloud\.com/tracks/(\d+)")


# ---------------------------------------------------------------- helpers


def _text(node: Tag | None) -> str | None:
    """Whitespace-normalised text of a node, or None when missing or empty."""
    if node is None:
        return None
    text = _WS.sub(" ", node.get_text()).strip()
    return text or None


def _meta(scope: Tag | None, prop: str) -> str | None:
    """``content`` of the first ``<meta itemprop=prop>`` directly in ``scope``'s item."""
    if scope is None:
        return None
    tag = scope.find("meta", itemprop=prop, recursive=False)
    if tag is None:
        return None
    value = str(tag.get("content", "")).strip()
    return value or None


def _abs(href: str | None) -> str | None:
    return urljoin(BASE_URL, href) if href else None


def _parse_ided(text: str | None) -> tuple[int | None, int | None]:
    """``"23 / 24"`` -> (23, 24); ``"all/24"`` -> (24, 24); anything else -> (None, None)."""
    match = _IDED.search(text or "")
    if not match:
        return None, None
    total = int(match.group(2))
    ided = total if match.group(1).lower() == "all" else int(match.group(1))
    return ided, total


def _parse_date(text: str | None) -> date | None:
    match = _ISO_DATE.search(text or "")
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _parse_timestamp(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


# ---------------------------------------------------------------- listing pages


_ONCLICK_URL = re.compile(r"window\.open\('(/tracklist/[^']+)'")


def _artwork_title(item: Tag) -> str:
    """Fallback title from the artwork's alt text ("<title> Artwork")."""
    img = item.find("img", alt=True)
    return str(img["alt"]).removesuffix(" Artwork").strip() if img else ""


def parse_index(html: str, platform: str) -> list[IndexEntry]:
    """Set entries on a source listing page (or the HTML of one AJAX page), in page order."""
    soup = BeautifulSoup(html, "html.parser")
    entries = []
    for item in soup.select("div.bItm.oItm[data-id]"):
        link = item.select_one("div.bTitle a[href]")
        # The set's page: the title link, else the row's onclick "window.open('/tracklist/…')".
        href = str(link["href"]) if link is not None else None
        if href is None and (match := _ONCLICK_URL.search(str(item.get("onclick", "")))):
            href = match.group(1)
        if href is None:
            continue
        if not is_safe_site_set_id(item["data-id"]):
            logger.warning("skipping a set with an unsafe id: %r", str(item["data-id"])[:80])
            continue
        ided, total = _parse_ided(_text(item.find("div", title="IDed tracks / total tracks")))
        entries.append(
            IndexEntry(
                site=SITE,
                platform=platform,
                site_set_id=str(item["data-id"]),
                set_url=_abs(href) or "",
                set_title=_text(link) or _artwork_title(item),
                listing_set_date=_parse_date(_text(item.find("div", title="tracklist date"))),
                listing_ided_count=ided,
                listing_track_count=total,
                has_youtube=item.find("i", title="with youtube video") is not None,
                has_soundcloud=item.find("i", title="with soundcloud link") is not None,
            )
        )
    return entries


def parse_index_ajax(body: str, platform: str) -> list[IndexEntry]:
    """Entries in a ``/ajax/get_data.php`` response: ``{"success": true, "data": "<html>"}``
    (a bare JSON string is accepted too)."""
    payload = json.loads(body)
    if isinstance(payload, dict):
        if not payload.get("success", True):
            raise ValueError(f"AJAX listing request failed: {str(payload)[:200]}")
        payload = payload.get("data") or ""
    if not isinstance(payload, str):
        raise ValueError(f"unexpected AJAX payload type: {type(payload).__name__}")
    return parse_index(payload, platform)


# ---------------------------------------------------------------- set pages


def _track_id_status(track_value: Tag | None, name_raw: str | None) -> IdStatus:
    """From the visible text: ``full_id`` for "ID - ID", ``partial_id`` when one part is ID
    ("Artist - ID", "ID - Title"), ``identified`` otherwise. The site's ``data-isided`` flag
    is kept separately (``site_ided_flag``): some fully named tracks lack it, and the page's
    own "IDed" count includes them."""
    # The site shows each unknown part (artist, title) as its own red "ID" span.
    red_ids = (
        sum((_text(span) or "").upper() == "ID" for span in track_value.select("span.redTxt"))
        if track_value is not None
        else 0
    )
    if red_ids >= 2 or (name_raw and _FULL_ID.match(name_raw)):
        return "full_id"
    if red_ids:
        return "partial_id"
    return "identified"


_FEAT_PREFIX = re.compile(r"^(?:ft\.?|feat\.?|featuring)\s+", re.IGNORECASE)
_JOIN_PREFIX = re.compile(r"^(?:&|,|and|vs\.?|x)\s+", re.IGNORECASE)


def _artist_link_name(link: Tag) -> tuple[str, str]:
    """Name and role (``artist``, ``featured``, ``remixer``) for one artist link.

    Three shapes: a main artist ``<span>Name<span class=tgHid><a/></span></span>``; a remixer
    ``<span>Name</span><span class=tgHid title="open remixer artist page"><a/></span>``; and an
    inline credit ``<span> ft. Name<a/></span>``.
    """
    parent = link.parent
    if parent is not None and "tgHid" in (parent.get("class") or []):
        if parent.get("title") == "open remixer artist page":
            name_span = parent.find_previous_sibling("span")
            return _text(name_span) or "", "remixer"
        holder = parent.parent
    else:
        holder = parent
    text = _text(holder) or ""
    if _FEAT_PREFIX.match(text):
        return _FEAT_PREFIX.sub("", text), "featured"
    return _JOIN_PREFIX.sub("", text), "artist"


def _parse_track(row: Tag, set_id: str, position: int) -> TrackRow:
    content = row.find(attrs={"itemprop": "tracks"})
    track_value = row.select_one("span.trackValue")
    number_raw = _text(row.select_one("span[id$='_tracknumber_value']"))

    cue_input = row.select_one("input[id$='_cue_seconds']")
    cue_raw = str(cue_input.get("value", "")).strip() if cue_input else ""
    cue_seconds = int(cue_raw) if cue_raw.isdigit() else None

    label_spans = row.select("span.trackLabel")
    label_raw = " / ".join(t for t in (_text(s) for s in label_spans) if t) or None
    label_link = row.find("a", title="open label page")

    artist_names, artist_urls, artist_roles = [], [], []
    if track_value is not None:
        for link in track_value.find_all("a", title="open artist page"):
            name, role = _artist_link_name(link)
            artist_names.append(name)
            artist_urls.append(_abs(str(link["href"])) or "")
            artist_roles.append(role)

    # A remix links the original track first and the remix itself last.
    track_links = track_value.find_all("a", title="open track page") if track_value else []
    track_link = track_links[-1] if track_links else None
    original = row.find("a", title=re.compile(r"^\w+ of track "))
    if original is None and len(track_links) >= 2:
        original = track_links[0]

    track_text_raw = _text(track_value)
    if track_text_raw and label_raw:
        track_raw = f"{track_text_raw} [{label_raw}]"
    else:
        track_raw = track_text_raw

    name_raw = _meta(content, "name")
    return TrackRow(
        set_id=set_id,
        track_position=position,
        track_number_raw=number_raw,
        is_played_with=(number_raw or "").lower() == "w/",
        cue_seconds=cue_seconds,
        site_row_id=str(row["data-id"]) if row.has_attr("data-id") else None,
        site_track_id=str(row["data-trackid"]) if row.has_attr("data-trackid") else None,
        track_text_raw=track_text_raw,
        label_raw=label_raw,
        track_raw=track_raw,
        name_raw=name_raw,
        artist_raw=_meta(content, "byArtist"),
        genre_raw=_meta(content, "genre"),
        duration_raw=_meta(content, "duration"),
        track_url=_abs(_meta(content, "url") or (str(track_link["href"]) if track_link else None)),
        label_url=_abs(str(label_link["href"])) if label_link else None,
        original_track_url=_abs(str(original["href"])) if original else None,
        artist_names=artist_names,
        artist_urls=artist_urls,
        artist_roles=artist_roles,
        remix_type_raw=_text(track_value.select_one("span.remixValue")) if track_value else None,
        id_status=_track_id_status(track_value, name_raw),
        site_ided_flag=row.get("data-isided") == "true",
    )


def _general_info(soup: BeautifulSoup) -> dict[str, Tag]:
    """The "General Information" label/value grid: label text -> value node."""
    header = soup.find("div", class_="h", string=re.compile("General Information"))
    grid = header.find_next_sibling("div", class_="sTab") if header else None
    if grid is None:
        return {}
    cells = grid.find_all("div", recursive=False)
    return {_text(cells[i]) or "": cells[i + 1] for i in range(0, len(cells) - 1, 2)}


_IFRAME_SRC = re.compile(r'<iframe[^>]*\ssrc="([^"]+)"')


def _media_url(link_type: str, media_id: str | None, node: Tag) -> str | None:
    """A playable URL: the canonical one for YouTube / SoundCloud, else the embed's src."""
    if link_type == "youtube" and media_id:
        return f"https://www.youtube.com/watch?v={media_id}"
    markup = str(node).replace("&amp;", "&")
    if link_type == "soundcloud":
        match = _SOUNDCLOUD_TRACK.search(markup)
        if match:
            return f"https://api.soundcloud.com/tracks/{match.group(1)}"
    match = _IFRAME_SRC.search(markup)
    return match.group(1) if match else None


def _parse_links(soup: BeautifulSoup, set_id: str) -> list[SetLinkRow]:
    """Media links (one per player) plus the 1001.tl short link."""
    source_names = {}
    for tab in soup.select("div.mediaTab[onclick]"):
        match = _MEDIA_TAB.search(str(tab["onclick"]))
        name = _text(tab.select_one("span.mediaTabTxt"))
        if match and name:
            source_names[match.group(1)] = name.lower().replace(" ", "_")

    links = []
    for node in soup.select("div.mediaLink[data-idsource]"):
        link_type = source_names.get(str(node["data-idsource"]), f"source_{node['data-idsource']}")
        media_id = next(
            (m.group(1) for c in node.get("class", []) if (m := _MEDIA_ITEM.match(c))), None
        )
        url = _media_url(link_type, media_id, node)
        links.append(SetLinkRow(set_id, link_type, media_id, url))

    short = soup.find("a", href=re.compile(r"^https://1001\.tl/"))
    if short is not None:
        links.append(SetLinkRow(set_id, "short_link", None, str(short["href"])))
    return links


def _split_title(title: str | None, source_name: str | None) -> tuple[str | None, str | None]:
    """``"DJ @ Boiler Room x Venue, Country 2026-11-10"`` -> (``"DJ"``, ``"x Venue, Country"``)."""
    if not title or " @ " not in title:
        return title, None
    dj, rest = title.split(" @ ", 1)
    if source_name and rest.startswith(source_name):
        rest = rest[len(source_name) :]
    rest = _ISO_DATE.sub("", rest).strip(" ,")
    return dj.strip() or None, rest or None


def parse(
    html: str,
    ref: SetRef,
    *,
    source_html_key: str,
    fetched_at: datetime,
    parsed_at: datetime,
) -> ParsedSet:
    """Parse one set page into its ``sets``, ``set_links`` and ``tracklists`` rows."""
    soup = BeautifulSoup(html, "html.parser")
    set_id = ref.set_id
    warnings: list[str] = []

    playlist = soup.find(attrs={"itemtype": re.compile(r"schema\.org/MusicPlaylist$")})
    if playlist is None:
        warnings.append("no_playlist_metadata")
    elif playlist.get("data-id") not in (None, ref.site_set_id):
        warnings.append("set_id_mismatch")

    rows = soup.select("div.tlpItem")
    tracks = [_parse_track(row, set_id, i) for i, row in enumerate(rows, start=1)]
    if not tracks:
        warnings.append("no_tracks")

    # Current pages: h1#pageTitle with /artist/ links; older pages (2024): div#pageTitle > h1
    # with /dj/ links. The playlist's name is the fallback title.
    h1 = soup.select_one("h1#pageTitle, #pageTitle h1")
    title = _text(h1) or _meta(playlist, "name") or ""
    if h1 is None:
        warnings.append("no_title_heading")
    source_link = h1.find("a", href=re.compile(r"^/source/")) if h1 else None
    dj_raw, event_raw = _split_title(title, _text(source_link))
    dj_links = h1.find_all("a", href=re.compile(r"^/(artist|dj)/")) if h1 else []

    info = _general_info(soup)
    set_date_raw = _meta(playlist, "datePublished")
    set_date = _parse_date(set_date_raw)
    if set_date is None:
        set_date = _parse_date(_SET_ID_IN_URL.sub("", ref.set_url))
        warnings.append("date_from_url" if set_date else "missing_date")

    ided_count, _ = _parse_ided(_text(info.get("IDed")))
    counted_ided = sum(t.site_ided_flag for t in tracks)  # the site counts its own flag
    if ided_count is not None and ided_count != counted_ided:
        warnings.append("ided_count_mismatch")

    published = soup.find("meta", itemprop="datePublished", content=re.compile("T"))
    modified = soup.find("meta", itemprop="dateModified")
    posted_by = info.get("Posted by")

    set_row = SetRow(
        set_id=set_id,
        site=SITE,
        platform=ref.platform,
        site_set_id=ref.site_set_id,
        set_url=ref.set_url,
        set_title_raw=title,
        dj_raw=dj_raw,
        dj_names=[_text(a) or "" for a in dj_links],
        dj_urls=[_abs(str(a["href"])) or "" for a in dj_links],
        set_date_raw=set_date_raw,
        set_date=set_date,
        event_raw=event_raw,
        genres_raw=[
            str(m["content"]) for m in playlist.find_all("meta", itemprop="genre", recursive=False)
        ]
        if playlist
        else [],
        duration_raw=_text(info.get("Duration")),
        track_count=len(tracks),
        ided_count=ided_count,
        full_id_count=sum(t.id_status == "full_id" for t in tracks),
        partial_id_count=sum(t.id_status == "partial_id" for t in tracks),
        tracklist_hash=tracklist_hash(tracks),
        page_published_at=_parse_timestamp(str(published["content"])) if published else None,
        page_modified_at=_parse_timestamp(str(modified["content"])) if modified else None,
        posted_by=_text(posted_by.find("a")) if posted_by else None,
        source_html_key=source_html_key,
        fetched_at=fetched_at,
        parsed_at=parsed_at,
        parser_version=PARSER_VERSION,
        bronze_schema_version=BRONZE_SCHEMA_VERSION,
        parse_warnings=warnings,
    )
    return ParsedSet(set_row=set_row, links=_parse_links(soup, set_id), tracks=tracks)


def set_ref_from_url(set_url: str, platform: str) -> SetRef:
    """A ``SetRef`` from a tracklist URL (used when seeding from the old cache)."""
    match = _SET_ID_IN_URL.search(set_url)
    if not match:
        raise ValueError(f"not a 1001tracklists tracklist URL: {set_url}")
    return SetRef(SITE, platform, match.group(1), _abs(set_url) or set_url)


# ---------------------------------------------------------------- discovery (network)

AJAX_URL = f"{BASE_URL}/ajax/get_data.php"
FULL_LISTING_COUNT = 10_000_000  # larger than any listing: one request returns every set


class DiscoveryError(RuntimeError):
    pass


@dataclass(frozen=True)
class Discovery:
    """What discovery found. ``stop_reason``: ``end_of_listing`` (the response held fewer sets
    than asked for, so it is the whole listing), ``count_reached`` (exactly ``count`` sets: the
    newest part only, by request), ``saved_index``, or ``access_limit`` / ``error: …`` when the
    site didn't answer. A partial discovery is not an error: the run continues with what was
    found, and sets found earlier but not yet fetched stay in the backlog (``cli.plan_run``)."""

    entries: list[IndexEntry]
    stop_reason: str

    @property
    def complete(self) -> bool:
        return self.stop_reason in ("end_of_listing", "count_reached", "saved_index")


def listing_request(platform, count: int, pos: int = 0) -> dict:
    """Form fields of the listing request the page itself sends on scroll; ``pos=0`` starts at
    the newest set, ``count`` sets are returned in one response."""
    return {
        "width": 1920,
        "type": "source",
        "idScrollObject": platform.source_id,
        "subtype": "tracklists",
        "count": count,
        "pos": pos,
        "order": "date",
    }


def discover(client, platform, *, count: int = FULL_LISTING_COUNT) -> Discovery:
    """The platform's listing, newest first, in ONE request.

    ``POST /ajax/get_data.php`` returns ``count`` listing entries from ``pos``; with a
    ``count`` larger than the listing it returns all of them (about 2 kB per set). One request
    replaces the page-by-page scroll walk (10 sets per request), which ran into the site's
    access limit for anonymous visitors after a few hundred sets.
    """
    result = client.post(
        AJAX_URL,
        data=listing_request(platform, count),
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
    )
    if not result.ok:
        return Discovery([], f"error: {result.outcome} ({result.http_status})")
    try:
        entries = parse_index_ajax(result.body.decode("utf-8", "replace"), platform.platform)
    except ValueError as exc:
        limited = "access limit" in str(exc).lower()
        return Discovery([], "access_limit" if limited else f"error: {str(exc)[:120]}")
    if not entries:
        raise DiscoveryError("the listing response has no sets; the markup may have changed")
    unique = list({e.site_set_id: e for e in entries}.values())
    return Discovery(unique, "count_reached" if len(entries) >= count else "end_of_listing")


_CHALLENGE = "you will be forwarded to the requested page"


def is_challenge_page(html: str) -> bool:
    """The site's bot check: served with HTTP 200, no tracklist, a "Please wait, you will be
    forwarded" message. Never stored or parsed as a set page."""
    return _CHALLENGE in html and "tlpItem" not in html


# ---------------------------------------------------------------- legacy cache

_CANONICAL = re.compile(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"')
_LOSSY = re.compile(r"\?")


def canonical_url(html: str) -> str | None:
    match = _CANONICAL.search(html)
    return match.group(1) if match else None


def cache_lost_characters(parsed: ParsedSet) -> bool:
    """True when names on a page decoded from the legacy cp1252 cache contain ``?``: characters
    outside cp1252 were replaced by ``?`` when the cache was written."""
    texts = [parsed.set_row.dj_raw or ""]
    for t in parsed.tracks:
        texts += [t.track_text_raw or "", t.artist_raw or ""]
    return any(_LOSSY.search(t) for t in texts)


__all__ = [
    "discover",
    "is_challenge_page",
    "canonical_url",
    "cache_lost_characters",
    "PARSER_VERSION",
    "SITE",
    "make_set_id",
    "parse",
    "parse_index",
    "parse_index_ajax",
    "set_ref_from_url",
]
