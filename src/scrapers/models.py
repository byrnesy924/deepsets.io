"""Records of the bronze contract (docs/web_scraper_design.md, "The bronze contract").

Each dataclass is one row of a bronze table. Field names are the parquet column names, so a
change here is a contract change: bump ``BRONZE_SCHEMA_VERSION`` and update the doc.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Literal

BRONZE_SCHEMA_VERSION = 1

# A site's own set id (1001tracklists "1qp11qkk", a ryser.id UUID, a Brizm slug) becomes part of
# storage keys and request URLs, so it must be plain: no path separators, dots, colons (a drive
# letter, or an NTFS stream on Windows) or other characters a scraped page could use to write
# outside its folder or change the URL requested.
_SAFE_SITE_SET_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def is_safe_site_set_id(value: object) -> bool:
    return isinstance(value, str) and _SAFE_SITE_SET_ID.fullmatch(value) is not None


IdStatus = Literal["identified", "partial_id", "full_id"]


def make_set_id(site: str, site_set_id: str) -> str:
    """Bronze set key, e.g. ``1001tracklists:1qp11qkk``. Stable across runs; never a name."""
    return f"{site}:{site_set_id}"


@dataclass(frozen=True)
class Platform:
    """A station or streaming platform as listed on one site (config, not code)."""

    site: str  # the website scraped, e.g. "1001tracklists"
    platform: str  # where the sets were played, e.g. "BoilerRoom"
    source_id: str  # the site's id for the platform's source page, e.g. "gpcruv"
    index_url: str


@dataclass(frozen=True)
class SetRef:
    """What is needed to fetch and parse one set page."""

    site: str
    platform: str
    site_set_id: str
    set_url: str

    @property
    def set_id(self) -> str:
        return make_set_id(self.site, self.site_set_id)


@dataclass(frozen=True)
class IndexEntry:
    """One set as shown in a platform's listing (a ``set_index`` row without the plan)."""

    site: str
    platform: str
    site_set_id: str
    set_url: str
    set_title: str
    listing_set_date: date | None
    listing_ided_count: int | None
    listing_track_count: int | None
    has_youtube: bool
    has_soundcloud: bool

    @property
    def set_id(self) -> str:
        return make_set_id(self.site, self.site_set_id)

    def ref(self) -> SetRef:
        return SetRef(self.site, self.platform, self.site_set_id, self.set_url)


@dataclass(frozen=True)
class TrackRow:
    """One ``tracklists`` row: one track in one set, as shown on the page."""

    set_id: str
    track_position: int  # 1-based order on the page
    track_number_raw: str | None
    is_played_with: bool
    cue_seconds: int | None
    site_row_id: str | None
    site_track_id: str | None
    track_text_raw: str | None  # visible "Artists - Title (Remix)"
    label_raw: str | None
    track_raw: str | None  # "<track_text_raw> [<label_raw>]": input to the track processor
    name_raw: str | None  # the site's schema.org name
    artist_raw: str | None  # the site's schema.org byArtist
    genre_raw: str | None
    duration_raw: str | None
    track_url: str | None
    label_url: str | None
    original_track_url: str | None
    artist_names: list[str]  # every artist link in the track text, in page order
    artist_urls: list[str]
    artist_roles: list[str]  # parallel to artist_names: artist, featured, remixer
    remix_type_raw: str | None  # the site's remix part, e.g. "Main Remix"
    id_status: IdStatus
    site_ided_flag: bool  # the site's data-isided marker on the row


@dataclass(frozen=True)
class SetLinkRow:
    """One ``set_links`` row: a media or short link for a set."""

    set_id: str
    link_type: str  # youtube, soundcloud, mixcloud, apple_music, short_link, ...
    media_id: str | None  # the platform's own id, e.g. a YouTube video id
    url: str | None


@dataclass(frozen=True)
class SetRow:
    """One ``sets`` row."""

    set_id: str
    site: str
    platform: str
    site_set_id: str
    set_url: str
    set_title_raw: str
    dj_raw: str | None
    dj_names: list[str]
    dj_urls: list[str]
    set_date_raw: str | None
    set_date: date | None
    event_raw: str | None
    genres_raw: list[str]
    duration_raw: str | None
    track_count: int
    ided_count: int | None
    full_id_count: int
    partial_id_count: int
    tracklist_hash: str
    page_published_at: datetime | None
    page_modified_at: datetime | None
    posted_by: str | None
    source_html_key: str
    fetched_at: datetime
    parsed_at: datetime
    parser_version: str
    bronze_schema_version: int
    parse_warnings: list[str]


@dataclass(frozen=True)
class SetIndexRow:
    """One ``set_index`` row: a set found by discovery, and what the plan decided for it."""

    set_id: str
    site: str
    platform: str
    site_set_id: str
    set_url: str
    set_title: str | None
    listing_set_date: date | None
    listing_ided_count: int | None
    listing_track_count: int | None
    discovered_at: datetime | None  # None for stored sets the listing walk didn't reach
    action: str  # fetch, refetch, skip
    reason: str


@dataclass(frozen=True)
class FetchLogRow:
    """One ``fetch_log`` row: one fetch attempt, including failures."""

    set_id: str
    set_url: str
    fetched_at: datetime
    http_status: int | None
    outcome: str  # ok, not_found, blocked, limited, rate_limited, error, disallowed, cache
    html_key: str | None
    payload_sha256: str | None
    bytes: int | None


@dataclass(frozen=True)
class ParsedSet:
    """Everything parsed from one set page."""

    set_row: SetRow
    links: list[SetLinkRow] = field(default_factory=list)
    tracks: list[TrackRow] = field(default_factory=list)


def tracklist_hash(tracks: list[TrackRow]) -> str:
    """SHA-256 of the canonical track rows: tells whether a re-fetch changed the tracklist.

    Hashes parsed rows rather than HTML, which differs on every load (ads, view counts).
    """
    payload = json.dumps([asdict(t) for t in tracks], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
