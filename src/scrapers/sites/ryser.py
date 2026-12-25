"""ryser.id adapter: machine-identified tracklists through the site's public read API.

ryser.id listens to the audio of a set and names the tracks it recognises
(docs/web_scraper_design.md, "ryser.id"). It scans the big YouTube channels daily, so it
covers new sets that nobody has written a tracklist for. It is a supplementary source:
roughly half of a set by time is identified, and its library only starts in 2026.

API (https://ryser.id/developers/api, checked 2026-12-06):
- ``GET /api/public/search?q=<text>&limit=50``: newest sets first; substring match on title and
  uploader; at most 50 results and no paging.
- ``GET /api/public/sets/<uuid>``: one set with its matched rows (unmatched segments are left
  out, so ``index`` has gaps).
- No key; 60 requests a minute per address; responses cached for 5 minutes.

Terms we follow (developers page "Fair use"):
- Link back to the set, artist or track page used. Every row keeps its ryser.id URL; show
  ``ATTRIBUTION`` wherever this data is shown.
- Do not republish whole tracklists as our own database. Bronze stays in private storage and is
  never committed (``data/raw/bronze/`` is gitignored); the published graph credits ryser.id.
- Do not present ryser.id identifications as our own: rows carry ``site = "ryser"``.

``robots.txt`` disallows ``/api/`` for crawlers in general, while the developers page invites
scripts to read ``/api/public/``. ``RyserClient`` therefore allows ``/api/public/`` only and
applies robots.txt to every other path.

Like the 1001tracklists adapter: ``discover`` and ``parse`` are separate, and ``parse`` is pure
(no network, no clock, no file system), so stored payloads can be re-parsed after a fix.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs, quote, urlsplit

from src.scrapers.http import PoliteClient, hosts_of
from src.scrapers.models import (
    BRONZE_SCHEMA_VERSION,
    IndexEntry,
    ParsedSet,
    Platform,
    SetLinkRow,
    SetRef,
    SetRow,
    TrackRow,
    is_safe_site_set_id,
    make_set_id,
    tracklist_hash,
)

logger = logging.getLogger(__name__)

SITE = "ryser"
BASE_URL = "https://ryser.id"
API_URL = f"{BASE_URL}/api/public"
PARSER_VERSION = f"{SITE}@2"  # bump whenever the parser's output can change
SEARCH_LIMIT = 50  # the API's maximum; it has no paging
ATTRIBUTION = "Tracklists identified by ryser.id (https://ryser.id)"

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_SET_URL = re.compile(rf"/(?:s|api/public/sets)/({_UUID})")
_YOUTUBE_SHORT = re.compile(r"youtu\.be/([A-Za-z0-9_-]{11})")


class DiscoveryError(RuntimeError):
    pass


# ------------------------------------------------------------------ sources (config)

_MONTHS = (
    "January February March April May June July August September October November December"
).split()


@dataclass(frozen=True)
class Source:
    """Which ryser.id sets belong to one platform.

    ``queries[0]`` runs every week; the rest only in ``full`` mode, to reach past the API's
    50-result cap when backfilling. A set matches when its uploader is one of ``uploaders``
    (lowercase, exact) or its title matches ``title_pattern``. Channel platforms (HÖR, Mixmag)
    match on uploader only, which keeps reposts and look-alike titles out.
    """

    platform: str
    queries: tuple[str, ...]
    uploaders: frozenset[str] = frozenset()
    title_pattern: re.Pattern[str] | None = None

    def matches(self, summary: dict) -> bool:
        uploader = (summary.get("uploader") or "").strip().lower()
        if uploader in self.uploaders:
            return True
        title = summary.get("title") or ""
        return bool(self.title_pattern and self.title_pattern.search(title))


SOURCES: dict[str, Source] = {
    s.platform: s
    for s in [
        Source(
            "BoilerRoom",
            (
                "boiler room",
                *(
                    f"boiler room {city}"
                    for city in (
                        "london berlin tokyo paris amsterdam lisbon mexico sydney "
                        "manchester glasgow lagos"
                    ).split()
                ),
                "boiler room new york",
                "boiler room la",
                "boiler room x",
                "boiler room festival",
            ),
            uploaders=frozenset({"boiler room"}),
            title_pattern=re.compile(r"\bboiler room\b", re.IGNORECASE),
        ),
        Source(
            "HOR",
            ("HÖR", *(f"HÖR - {month}" for month in _MONTHS)),
            uploaders=frozenset({"hör berlin"}),
        ),
        Source(
            "Mixmag",
            ("Mixmag", "Mixmag Lab", "Burn Energy Tour", "Mixmag Live", "Mixmag Presents"),
            uploaders=frozenset({"mixmag"}),
        ),
        # SECTION.: no sets on ryser.id as of 2026-12-06 (a search finds only unrelated NTS
        # shows). Discovery finding nothing fails the bronze quality check, so it stays out
        # until ryser.id carries the channel. Add the uploader name exactly as ryser.id shows it.
        # Source("Section", ("SECTION.",), uploaders=frozenset({"section."})),
        Source(
            "ADE",
            ("ADE", "amsterdam dance event", "ADE 2026", "ADE 2025"),
            # Case-sensitive: "ADE" as a word, never the letters inside "Anjunadeep".
            title_pattern=re.compile(r"\bADE\b|(?i:amsterdam dance event)"),
        ),
        Source(
            "Awakenings",
            ("awakenings", "awakenings festival", "awakenings ADE"),
            uploaders=frozenset({"awakenings"}),
            title_pattern=re.compile(r"\bawakenings\b", re.IGNORECASE),
        ),
        Source(
            "Creamfields",
            ("creamfields", "creamfields 2026", "creamfields 2025"),
            title_pattern=re.compile(r"\bcreamfields\b", re.IGNORECASE),
        ),
    ]
}


def search_url(query: str, limit: int = SEARCH_LIMIT) -> str:
    return f"{API_URL}/search?limit={limit}&q={quote(query)}"


PLATFORMS = [
    Platform(
        site=SITE,
        platform=s.platform,
        source_id=s.queries[0],
        index_url=search_url(s.queries[0]),
    )
    for s in SOURCES.values()
]


def get_platform(name: str) -> Platform:
    for platform in PLATFORMS:
        if platform.platform.lower() == name.lower():
            return platform
    known = ", ".join(p.platform for p in PLATFORMS)
    raise ValueError(f"Unknown ryser.id platform {name!r}; known: {known}")


# ------------------------------------------------------------------ HTTP


class RyserClient(PoliteClient):
    """``PoliteClient`` that may read the documented public API (see the module docstring).

    The defaults keep well under the 60-a-minute limit: about one request every 2-3 s.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("allowed_hosts", hosts_of(BASE_URL))
        kwargs.setdefault("min_delay", 2.0)
        kwargs.setdefault("jitter", 1.0)
        super().__init__(**kwargs)

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.netloc == "ryser.id" and parts.path.startswith("/api/public/"):
            return True
        return super().allowed(url)


# ------------------------------------------------------------------ urls and refs


def page_url(site_set_id: str) -> str:
    return f"{BASE_URL}/s/{site_set_id}"


def fetch_url(ref: SetRef) -> str:
    """The API url for a set. ``ref.set_url`` is the public page, kept for attribution."""
    return f"{API_URL}/sets/{ref.site_set_id}"


def set_ref_from_url(set_url: str, platform: str) -> SetRef:
    match = _SET_URL.search(set_url)
    if not match:
        raise ValueError(f"Not a ryser.id set url: {set_url}")
    return SetRef(SITE, platform, match.group(1), page_url(match.group(1)))


def _youtube_id(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    if "youtube.com" in parts.netloc:
        return (parse_qs(parts.query).get("v") or [None])[0]
    short = _YOUTUBE_SHORT.search(url)
    return short.group(1) if short else None


def _link_type(url: str | None) -> str | None:
    if not url:
        return None
    host = urlsplit(url).netloc
    for name in ("youtube", "soundcloud", "mixcloud"):
        if name in host or (name == "youtube" and "youtu.be" in host):
            return name
    return "other"


# ------------------------------------------------------------------ discovery


def parse_search(body: str | bytes, source: Source) -> list[IndexEntry]:
    """Index entries for the sets in one search response that belong to ``source``."""
    sets = json.loads(body).get("sets") or []
    entries = []
    for summary in sets:
        if not summary.get("id") or not source.matches(summary):
            continue
        if not is_safe_site_set_id(summary["id"]):
            logger.warning("skipping a set with an unsafe id: %r", str(summary["id"])[:80])
            continue
        link_type = _link_type(summary.get("source_url"))
        entries.append(
            IndexEntry(
                site=SITE,
                platform=source.platform,
                site_set_id=summary["id"],
                set_url=page_url(summary["id"]),
                set_title=summary.get("title") or "",
                listing_set_date=None,  # the API has no performance date
                listing_ided_count=summary.get("identified_tracks"),
                # None turns off the "listing changed" recheck: a set's rows only change if
                # ryser.id analyses it again, and its identified count can differ from the rows
                # the set endpoint returns (uncertain matches are left out there).
                listing_track_count=None,
                has_youtube=link_type == "youtube",
                has_soundcloud=link_type == "soundcloud",
            )
        )
    return entries


def discover(
    client, platform: Platform, *, known_ids: set[str] | frozenset[str] = frozenset(), full=False
) -> list[IndexEntry]:
    """Sets ryser.id holds for ``platform``. Weekly runs use the first query; ``full`` runs every
    query in the source (backfill). The API returns at most 50 per query, newest first, so a
    query whose 50 results are all new may have missed older sets: that is logged."""
    source = SOURCES[platform.platform]
    queries = source.queries if full else source.queries[:1]
    entries: dict[str, IndexEntry] = {}
    for query in queries:
        result = client.get(search_url(query))
        if not result.ok:
            raise DiscoveryError(f"search {query!r}: {result.outcome} ({result.http_status})")
        body = result.body.decode("utf-8")
        returned = len(json.loads(body).get("sets") or [])
        found = parse_search(body, source)
        if returned >= SEARCH_LIMIT and not any(e.set_id in known_ids for e in found):
            logger.warning(
                "%s: search %r hit the %d cap with no known sets; older sets may be missed "
                "(run with --full to backfill)",
                platform.platform,
                query,
                SEARCH_LIMIT,
            )
        for entry in found:
            entries.setdefault(entry.site_set_id, entry)
    return list(entries.values())


# ------------------------------------------------------------------ parse


_LIVE_FROM_VENUE = re.compile(r"^Live from .+? - (.+?) - \d")  # "Live from X @ ADE - DJ - 23 Oct"
_AFTER_DJ = re.compile(
    r"\s+DJ Set\b|\s+[–-]\s+|\s+(?:live (?:at|from)|in the)\s+", re.IGNORECASE
)  # "DJ DJ Set – Event", "DJ - Live at", "DJ LIVE FROM", "DJ in the Mixmag Lab"
_NOT_A_DJ = ("global dj broadcast",)  # radio show titles: the host is the uploader


def dj_from_title(title: str | None, uploader: str | None = None) -> str | None:
    """The DJ part of a set title, as written (no case or "(Live)" clean-up: the clean job's).

    Forms seen on these channels (2026-12-06): "DJ | Event", "Series - DJ | HÖR - date" (HÖR),
    "DJ DJ Set – Event | @beatport", "DJ - Live at Event", "DJ LIVE FROM Event",
    "DJ in the Mixmag Lab London", "Live from Venue @ ADE - DJ - date". A title in none of
    these forms gives None rather than a guess.
    """
    if not title:
        return None
    if match := _LIVE_FROM_VENUE.match(title):
        return match.group(1).strip() or None
    found_separator = " | " in title
    head = title.split(" | ", 1)[0].strip()
    if (uploader or "").strip().lower() == "hör berlin" and " - " in head:
        head = head.rsplit(" - ", 1)[1].strip()
    parts = _AFTER_DJ.split(head, maxsplit=1)
    if len(parts) > 1:
        head, found_separator = parts[0].strip(), True
    if not found_separator or not head or head.lower().startswith(_NOT_A_DJ):
        return None
    return head


def _timestamp(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _seconds(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _slug(url: str | None) -> str | None:
    return url.rstrip("/").rsplit("/", 1)[-1] if url else None


def _parse_track(row: dict, set_id: str, position: int) -> TrackRow:
    artist, title = row.get("artist"), row.get("title")
    text = f"{artist} - {title}" if artist and title else (title or artist)
    artist_url = row.get("artist_url")
    return TrackRow(
        set_id=set_id,
        track_position=position,
        track_number_raw=None if row.get("index") is None else str(row["index"]),
        is_played_with=False,
        cue_seconds=_seconds(row.get("start_seconds")),
        site_row_id=None if row.get("index") is None else str(row["index"]),
        site_track_id=_slug(row.get("track_url")),
        track_text_raw=text,
        label_raw=None,
        track_raw=text,
        name_raw=title,
        artist_raw=artist,
        genre_raw=None,
        duration_raw=None,
        track_url=row.get("track_url"),
        label_url=None,
        original_track_url=None,
        # One entry: ryser.id gives the artist credit as one string ("A & B") and a page for the
        # main artist only. Splitting the credit is the clean job's work, as for 1001tracklists.
        artist_names=[artist] if artist else [],
        artist_urls=[artist_url or ""] if artist else [],
        artist_roles=["artist"] if artist else [],
        remix_type_raw=None,
        id_status="identified",  # the set endpoint returns matched rows only
        site_ided_flag=True,  # ryser.id's "status": "matched"
    )


def parse(
    body: str,
    ref: SetRef,
    *,
    source_html_key: str,
    fetched_at: datetime,
    parsed_at: datetime,
) -> ParsedSet:
    """One ``/api/public/sets/<id>`` response -> bronze rows. Pure.

    BPM and key are in the stored payload but not in the bronze contract yet
    (docs/web_scraper_design.md, ryser.id): a re-parse adds them once it has columns for them.
    """
    data = json.loads(body)
    set_id = make_set_id(SITE, ref.site_set_id)
    warnings: list[str] = []
    if data.get("id") and data["id"] != ref.site_set_id:
        warnings.append("id_mismatch")

    rows = [r for r in data.get("tracks") or [] if r.get("status", "matched") == "matched"]
    if len(rows) != len(data.get("tracks") or []):
        warnings.append("unmatched_rows_dropped")
    rows.sort(key=lambda r: (_seconds(r.get("start_seconds")) or 0, r.get("index") or 0))
    tracks = [_parse_track(r, set_id, i) for i, r in enumerate(rows, start=1)]
    if not tracks:
        warnings.append("no_tracks")

    links = [SetLinkRow(set_id, "ryser", ref.site_set_id, data.get("url") or ref.set_url)]
    source_url = data.get("source_url")
    if source_url:
        link_type = _link_type(source_url)
        media_id = _youtube_id(source_url) if link_type == "youtube" else None
        links.append(SetLinkRow(set_id, link_type, media_id, source_url))

    title = data.get("title") or ""
    dj = dj_from_title(title, data.get("uploader"))
    duration = data.get("duration_seconds")
    set_row = SetRow(
        set_id=set_id,
        site=SITE,
        platform=ref.platform,
        site_set_id=ref.site_set_id,
        set_url=data.get("url") or ref.set_url,
        set_title_raw=title,
        dj_raw=dj,
        dj_names=[dj] if dj else [],
        dj_urls=[],
        set_date_raw=None,  # ryser.id has no performance or upload date
        set_date=None,
        event_raw=data.get("uploader"),
        genres_raw=[],
        duration_raw=None if duration is None else str(duration),
        track_count=len(tracks),
        ided_count=data.get("identified_tracks"),
        full_id_count=0,
        partial_id_count=0,
        tracklist_hash=tracklist_hash(tracks),
        page_published_at=_timestamp(data.get("finished_at")),  # when the analysis finished
        page_modified_at=None,
        posted_by=data.get("origin"),  # "library" (ryser.id's own scan) or "community"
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
    "PARSER_VERSION",
    "PLATFORMS",
    "SITE",
    "SOURCES",
    "DiscoveryError",
    "RyserClient",
    "discover",
    "dj_from_title",
    "fetch_url",
    "get_platform",
    "parse",
    "parse_search",
    "set_ref_from_url",
]
