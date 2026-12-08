"""Pure matching of undated sets to dated reference sets. No I/O, no clock.

Evidence per (target, reference) pair:
- ``video_ids``: a YouTube video id the two share.
- ``name_score``: the share of the reference's DJ names (split on "&", "b2b", "x", ",", "vs")
  found as whole words in the target's text (title, DJ field, event, YouTube title).
- ``overlap``: tracks the two share, compared by the normalised title core (the title after
  "Artist - ", without bracketed parts like "(Original Mix)"). ``ratio`` is the overlap over the
  shorter tracklist.

The first rule that holds decides the method (see the package docstring for their order). A
fuzzy rule with two equally good candidates on different dates is ``ambiguous``: no date.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta

# Thresholds, set by reviewing the Brizm Boiler Room matches (2026-12-07; design doc). DJs replay
# their own signature tracks, so 2 shared tracks with the same DJ often means another set.
NAME_MIN = 0.5  # share of the reference's DJ names found in the target's text
DJ_TRACKS_MIN_OVERLAP = 3  # DJ name + at least this many shared tracks ...
DJ_TRACKS_MIN_RATIO = 0.15  # ... and this share of the shorter tracklist,
DJ_TRACKS_SURE_OVERLAP = 4  # or at least this many, whatever the share
TRACKS_ONLY_MIN_OVERLAP = 4  # no DJ name: this many shared tracks ...
TRACKS_ONLY_MIN_RATIO = 0.25  # ... and this share of the shorter tracklist
MIN_NAME_CHARS = 3  # DJ names shorter than this ("DJ", "M") can't be matched on their own

CONFIDENCE = {
    "video_id": "high",
    "dj_tracks": "high",
    "tracks_only": "medium",
    "youtube_upload": "medium",
    "dj_only": "low",
    "none": None,
}

_NON_WORD = re.compile(r"[^0-9a-z]+")
_BRACKETS = re.compile(r"[\(\[].*?[\)\]]")
_DJ_SPLIT = re.compile(r"\s+(?:&|b2b|b3b|x|vs\.?|and|with|presents)\s+|\s*,\s*", re.IGNORECASE)
_STOP_TITLES = {"", "id", "untitled", "intro", "outro", "unknown", "edit", "remix", "dub"}
# Words that say nothing about which event it was.
_EVENT_STOP = {
    "boiler", "room", "mixmag", "lab", "awakenings", "festival", "the", "and", "dj", "set",
    "live", "presents", "stream", "session", "united", "states", "kingdom", "germany",
    "netherlands", "france", "spain", "italy", "online", "broadcast", "edition",
}  # fmt: skip
UPLOAD_GRACE_DAYS = 7  # a reference dated after the video's upload (plus this) can't be it


def norm(text: str | None) -> str:
    """Lowercase ASCII words separated by single spaces: "Sven Väth!" -> "sven vath"."""
    if not isinstance(text, str) or not text:  # None and pandas NaN
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return _NON_WORD.sub(" ", text.replace("&", " and ")).strip()


def dj_parts(dj: str | None) -> list[str]:
    """Normalised individual DJ names: "Ben UFO b2b Joy Orbison" -> ["ben ufo", "joy orbison"]."""
    parts = [norm(p) for p in _DJ_SPLIT.split(dj if isinstance(dj, str) else "")]
    return [p for p in parts if len(p.replace(" ", "")) >= MIN_NAME_CHARS]


def track_key(text: str | None) -> str | None:
    """Comparable key for one track from its "Artist - Title (Mix)" text; None for IDs."""
    if not isinstance(text, str) or not text:
        return None
    title = text.split(" - ", 1)[1] if " - " in text else text
    key = norm(_BRACKETS.sub(" ", title))
    if key in _STOP_TITLES or len(key) < 3:
        return None
    return key


@dataclass(frozen=True)
class SetInfo:
    """One set, reduced to what matching needs."""

    set_id: str
    site: str
    platform: str
    text: str  # normalised title / DJ / event text, padded with spaces for whole-word search
    dj_names: tuple[str, ...]  # normalised DJ names (references)
    set_date: date | None
    video_ids: frozenset[str] = frozenset()
    track_keys: frozenset[str] = frozenset()
    dj_raw: str | None = None
    event_words: frozenset[str] = frozenset()  # distinctive event words (references)


def make_set_info(
    *,
    set_id: str,
    site: str,
    platform: str,
    texts: list[str | None],
    dj: str | None = None,
    dj_names: list[str] | None = None,
    set_date: date | None = None,
    video_ids=(),
    tracks=(),
    event: str | None = None,
) -> SetInfo:
    names = [n for name in (dj_names or []) for n in dj_parts(name)] or dj_parts(dj)
    return SetInfo(
        set_id=set_id,
        site=site,
        platform=platform,
        text=f" {norm(' '.join(t for t in texts if isinstance(t, str)))} ",
        dj_names=tuple(dict.fromkeys(names)),
        set_date=set_date,
        video_ids=frozenset(v for v in video_ids if v),
        track_keys=frozenset(k for t in tracks if (k := track_key(t))),
        dj_raw=dj if isinstance(dj, str) else None,
        event_words=frozenset(
            w for w in norm(event).split() if w not in _EVENT_STOP and len(w) > 2
        ),
    )


@dataclass(frozen=True)
class Candidate:
    ref: SetInfo
    name_score: float
    overlap: int
    ratio: float
    shared_video: bool
    event_ok: bool = True  # the reference has no event, or one of its words is in the target

    @property
    def method(self) -> str | None:
        if self.shared_video:
            return "video_id"
        named = self.name_score >= NAME_MIN
        enough = self.overlap >= DJ_TRACKS_SURE_OVERLAP or (
            self.overlap >= DJ_TRACKS_MIN_OVERLAP and self.ratio >= DJ_TRACKS_MIN_RATIO
        )
        if named and enough and self.event_ok:
            return "dj_tracks"
        if self.overlap >= TRACKS_ONLY_MIN_OVERLAP and self.ratio >= TRACKS_ONLY_MIN_RATIO:
            return "tracks_only"
        if named and self.overlap == 0 and self.event_ok:
            return "dj_only"
        return None


def compare(target: SetInfo, ref: SetInfo) -> Candidate:
    words = set(target.text.split())
    event_ok = not ref.event_words or bool(ref.event_words & words)
    names = ref.dj_names
    name_score = sum(f" {n} " in target.text for n in names) / len(names) if names else 0.0
    overlap = len(target.track_keys & ref.track_keys)
    shorter = min(len(target.track_keys), len(ref.track_keys))
    return Candidate(
        ref=ref,
        name_score=name_score,
        overlap=overlap,
        ratio=overlap / shorter if shorter else 0.0,
        shared_video=bool(target.video_ids & ref.video_ids),
        event_ok=event_ok,
    )


@dataclass(frozen=True)
class MatchResult:
    set_id: str
    site: str
    platform: str
    set_date: date | None
    method: str  # video_id, dj_tracks, tracks_only, youtube_upload, dj_only, none
    confidence: str | None
    ref_set_id: str | None = None
    ref_dj: str | None = None
    name_score: float | None = None
    track_overlap: int | None = None
    overlap_ratio: float | None = None
    candidates: int = 0  # references that passed some rule
    note: str | None = None  # e.g. "ambiguous: 2 candidates"
    youtube_published_at: date | None = None
    # dj_only: the matched reference's date, NOT applied to set_date. Reviewed 2026-12-07: about
    # half of DJ-only matches were another set by the same DJ. For manual review only.
    candidate_date: date | None = None


_RANK = {"video_id": 0, "dj_tracks": 1, "tracks_only": 2, "dj_only": 3}


def _sort_key(c: Candidate):
    return (_RANK[c.method], -c.overlap, -c.ratio, -c.name_score, c.ref.set_id)


def best_candidate(
    target: SetInfo, refs: list[SetInfo], not_after: date | None = None
) -> tuple[Candidate | None, int, str]:
    """The winning reference, how many passed a rule, and a note (ambiguity). ``not_after``:
    the video's upload date; a fuzzy reference dated later (beyond the grace) is impossible."""
    passing = [c for ref in refs if (c := compare(target, ref)).method]
    if not_after is not None:
        limit = not_after + timedelta(days=UPLOAD_GRACE_DAYS)
        passing = [
            c
            for c in passing
            if c.method == "video_id" or c.ref.set_date is None or c.ref.set_date <= limit
        ]
    if not passing:
        return None, 0, ""
    passing.sort(key=_sort_key)
    best = passing[0]
    rivals = [
        c
        for c in passing[1:]
        if c.method == best.method
        and c.overlap == best.overlap
        and c.ref.set_date != best.ref.set_date
    ]
    if rivals and best.method != "video_id":
        return None, len(passing), f"ambiguous: {len(rivals) + 1} {best.method} candidates"
    return best, len(passing), ""


def match_set(
    target: SetInfo,
    refs: list[SetInfo],
    upload_dates: dict[str, date] | None = None,
) -> MatchResult:
    """Date one target set. ``upload_dates``: YouTube upload date by video id (may be empty)."""
    upload = next(
        (upload_dates[v] for v in sorted(target.video_ids) if v in (upload_dates or {})), None
    )
    best, n, note = best_candidate(target, refs, upload)
    base = dict(
        set_id=target.set_id,
        site=target.site,
        platform=target.platform,
        candidates=n,
        youtube_published_at=upload,
    )
    if best is not None and best.method != "dj_only":
        return _result(base, best, note)
    if upload is not None:
        return MatchResult(
            **base,
            set_date=upload,
            method="youtube_upload",
            confidence=CONFIDENCE["youtube_upload"],
            note=note or "upload date, not the performance date",
        )
    if best is not None:  # dj_only
        return _result(base, best, note)
    return MatchResult(**base, set_date=None, method="none", confidence=None, note=note or None)


def _result(base: dict, c: Candidate, note: str) -> MatchResult:
    dj_only = c.method == "dj_only"
    return MatchResult(
        **base,
        set_date=None if dj_only else c.ref.set_date,
        candidate_date=c.ref.set_date if dj_only else None,
        method=c.method,
        confidence=CONFIDENCE[c.method],
        ref_set_id=c.ref.set_id,
        ref_dj=c.ref.dj_raw,
        name_score=round(c.name_score, 3),
        track_overlap=c.overlap,
        overlap_ratio=round(c.ratio, 3),
        note=note or None,
    )


def fuzzy_only(target: SetInfo, refs: list[SetInfo]) -> Candidate | None:
    """Best non-video candidate: used to check the fuzzy rules against video-id matches."""
    stripped = SetInfo(**{**target.__dict__, "video_ids": frozenset()})
    best, _, _ = best_candidate(stripped, refs)
    return best
