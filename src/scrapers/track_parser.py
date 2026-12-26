"""Step 2: split a raw track string into artists, title, remixers, remix type and labels.

Input is the bronze ``tracklists`` row: ``track_raw`` in the site's copy format plus the site's
own structured hints, which anchor the split when present::

    Rhyze - Free (Louie Vega Main Remix) [NURVOUS]
    └─┬─┘   └┬─┘  └───┬────┘ └───┬────┘  └──┬──┘
    artists title  remixers  remix_type   labels

Grammar: ``<artists> [ft. <featured>] - <title> [(<parenthetical>)]* [[<label> / <label>]]``.

- **Labels** come off first: ``[...]`` at the end, split on `` / `` (a label may itself hold
  `` - `` or a parent label in parentheses: ``[MAGIK MUZIK (BLACK HOLE)]``).
- **Artist / title** split on the `` - `` that leaves the site's ``byArtist`` on the left, else
  the first one.
- **Featured artists**: ``ft.`` / ``feat.`` on the artist side, or a ``(feat. X)`` group.
- **Version**: the trailing parenthetical that ends in the site's remix type (``remixValue``),
  or, without that hint, in a known type word (Remix, Edit, Mix, Rework, VIP, ...) with its
  qualifiers (Main, Extended, Club, ...). What precedes the type is the remixer credit.
  Other parentheticals stay in the title ("Bang Bang (My Baby Shot Me Down)").
- **Names** split like the clean job (``&``, ``and``, ``x``, ``b2b``, plus ``,`` and ``vs.``;
  spaces required, so "X&G" stays whole; never before "the"; never inside
  ``src/resources/no_split_names.txt`` names).

Every row records the rules it used (``parse_rules``), ``warnings`` and a ``confidence``
(``high``: agrees with the site's hints; ``medium``: no hints to check against; ``low``: a
warning fired). Pure functions; the command line at the bottom reads bronze and writes
``data/processed/tracks_parsed.parquet``.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

PROCESSOR_VERSION = "track_parser@1"

_WS = re.compile(r"\s+")
_LABEL = re.compile(r"\s*\[([^\[\]]+)\]\s*$")
_FEAT = re.compile(r"\s+(?:ft\.?|feat\.?|featuring)\s+", re.IGNORECASE)
_FEAT_GROUP = re.compile(r"^(?:ft\.?|feat\.?|featuring)\s+(.+)$", re.IGNORECASE)
_NAME_SPLIT = re.compile(r"\s+(?:&|and|x|b2b|vs\.?)\s+(?!the\b)|\s*,\s+", re.IGNORECASE)
_VS = re.compile(r"\s+vs\.?\s+", re.IGNORECASE)

# Last word of a version credit, and the kind it maps to.
TYPE_KINDS = {
    "remix": "remix", "rmx": "remix", "re-mix": "remix",
    "edit": "edit", "re-edit": "edit", "reedit": "edit", "cut": "edit",
    "mix": "mix",
    "rework": "rework", "re-work": "rework", "refix": "rework", "flip": "rework",
    "redux": "rework", "rerub": "rework", "re-rub": "rework", "remake": "rework",
    "reinterpretation": "rework", "interpretation": "rework", "treatment": "rework",
    "bootleg": "bootleg", "boot": "bootleg",
    "vip": "vip",
    "dub": "dub",
    "acappella": "acapella", "acapella": "acapella", "a cappella": "acapella",
    "instrumental": "instrumental",
    "blend": "mashup", "mashup": "mashup", "mash-up": "mashup",
    "version": "version", "remaster": "remaster", "remastered": "remaster",
    "cover": "cover", "reprise": "version", "tool": "tool",
}  # fmt: skip
# Words that qualify a type ("Main Remix", "Extended Mix") rather than name a remixer.
QUALIFIERS = {
    "original", "extended", "radio", "club", "main", "vocal", "instrumental", "dub", "short",
    "long", "full", "album", "single", "clean", "explicit", "special", "deep", "dark", "peak",
    "time", "late", "night", "afterhours", "classic", "disco", "piano", "acid", "tech", "hard",
    "techno", "house", "garage", "bass", "dj", "re", "alternative", "alt", "unreleased",
    "private", "festival", "rave", "jungle", "tribal", "underground", "bonus", "intro",
    "outro", "12''", '12"', "7''", '7"', "12", "7", "inch",
}  # fmt: skip
_TYPE_WORDS = sorted(TYPE_KINDS, key=len, reverse=True)
_TYPE_AT_END = re.compile(
    r"(?:^|\s)((?:(?:"
    + "|".join(re.escape(q) for q in QUALIFIERS)
    + r")\s+)*(?:"
    + "|".join(re.escape(t) for t in _TYPE_WORDS)
    + r"))$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedTrack:
    artists: list[str] = field(default_factory=list)
    featured_artists: list[str] = field(default_factory=list)
    title: str | None = None
    version_raw: str | None = None  # the whole version parenthetical
    remixers: list[str] = field(default_factory=list)
    remix_type: str | None = None  # e.g. "Main Remix", "Extended Mix", "VIP"
    remix_kind: str | None = None  # remix, edit, mix, rework, bootleg, vip, dub, ...
    labels: list[str] = field(default_factory=list)
    artist_is_id: bool = False
    title_is_id: bool = False
    remixer_is_id: bool = False  # "(ID Remix)"
    is_mashup: bool = False
    parse_rules: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confidence: str = "high"

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- helpers


def _clean(text: str | None) -> str:
    return _WS.sub(" ", text or "").strip()


def split_names(text: str | None, no_split: tuple[str, ...] | list[str] = ()) -> list[str]:
    """Split a credit into names, keeping ``no_split`` names whole (case-insensitive)."""
    text = _clean(text)
    if not text:
        return []
    tokens = {}
    for i, name in enumerate(no_split):
        pattern = re.compile(re.escape(name), re.IGNORECASE)
        if pattern.search(text):
            token = f"\x00{i}\x00"
            text = pattern.sub(lambda m, t=token: (tokens.setdefault(t, m.group(0)), t)[1], text)
    parts = [p.strip() for p in _NAME_SPLIT.split(text)]
    for token, original in tokens.items():
        parts = [p.replace(token, original) for p in parts]
    return [p for p in parts if p]


def _is_id(text: str | None) -> bool:
    return _clean(text).upper() == "ID"


def _trailing_groups(title: str) -> tuple[str, list[str]]:
    """Peel parenthesised groups off the end: ``"A (b) (c)"`` -> (``"A"``, [``"b"``, ``"c"``]).
    Nested parentheses stay inside their group."""
    groups: list[str] = []
    rest = title.rstrip()
    while rest.endswith(")"):
        depth, start = 0, None
        for i in range(len(rest) - 1, -1, -1):
            depth += {")": 1, "(": -1}.get(rest[i], 0)
            if depth == 0:
                start = i
                break
        if start is None or start == 0:
            break  # unbalanced, or the whole title is in parentheses
        groups.insert(0, rest[start + 1 : -1].strip())
        rest = rest[:start].rstrip()
    return rest, groups


def _split_artist_title(text: str, artist_raw: str | None) -> tuple[str | None, str, list[str]]:
    """(artist side, title side, rules)."""
    positions = [m.start() for m in re.finditer(r" - ", text)]
    if not positions:
        if artist_raw and text.startswith(artist_raw):
            return artist_raw, text[len(artist_raw) :].lstrip(" -"), ["site_artist_no_dash"]
        return None, text, ["no_separator"]
    if artist_raw:
        for p in positions:
            left = text[:p]
            if left == artist_raw or _FEAT.split(left, maxsplit=1)[0] == artist_raw:
                return left, text[p + 3 :], ["site_artist_anchor"]
    rules = ["first_dash"] + (["ambiguous_dash"] if len(positions) > 1 else [])
    return text[: positions[0]], text[positions[0] + 3 :], rules


def _version_from_group(group: str, remix_type_raw: str | None) -> tuple[str, str] | None:
    """(remixer credit, type) when ``group`` is a version credit, else None."""
    if remix_type_raw:
        rt = _clean(remix_type_raw)
        if group.lower().endswith(rt.lower()) and (
            len(group) == len(rt) or group[-len(rt) - 1] == " "
        ):
            return group[: -len(rt)].strip(), group[-len(rt) :]
        return None
    match = _TYPE_AT_END.search(group)
    if not match:
        return None
    return group[: match.start(1)].strip(), match.group(1)


_TYPE_WORD = re.compile(
    r"(?<![\w-])(" + "|".join(re.escape(t) for t in _TYPE_WORDS) + r")(?![\w-])", re.IGNORECASE
)


def _kind(remix_type: str | None) -> str | None:
    """The kind of the last type word in the credit: "Mix 95" -> mix, "2022 Rework" ->
    rework, "Clean Radio Tool" -> tool; ``other`` when there is none."""
    if not remix_type:
        return None
    words = _TYPE_WORD.findall(remix_type)
    return TYPE_KINDS[words[-1].lower()] if words else "other"


# ---------------------------------------------------------------- the parser


def parse_track(
    track_raw: str | None,
    *,
    artist_raw: str | None = None,
    remix_type_raw: str | None = None,
    label_raw: str | None = None,
    no_split: tuple[str, ...] | list[str] = (),
) -> ParsedTrack:
    text = _clean(track_raw)
    rules: list[str] = []
    warnings: list[str] = []
    if not text:
        return ParsedTrack(warnings=["empty"], confidence="low")
    artist_raw = _clean(artist_raw) or None
    remix_type_raw = _clean(remix_type_raw) or None
    label_raw = _clean(label_raw) or None

    # 1. Labels.
    labels: list[str] = []
    if label_raw and text.endswith(f"[{label_raw}]"):
        text = text[: -len(label_raw) - 2].rstrip()
        labels = [x.strip() for x in label_raw.split(" / ") if x.strip()]
        rules.append("site_label")
    elif match := _LABEL.search(text):
        labels = [x.strip() for x in match.group(1).split(" / ") if x.strip()]
        text = text[: match.start()].rstrip()
        rules.append("label_brackets")

    # 2. Artist side / title side.
    artist_side, title_side, split_rules = _split_artist_title(text, artist_raw)
    rules += split_rules
    if "no_separator" in split_rules or "ambiguous_dash" in split_rules:
        warnings.append(split_rules[-1])

    # 3. Artists and featured artists.
    artists: list[str] = []
    featured: list[str] = []
    artist_is_id = _is_id(artist_side)
    is_mashup = False
    if artist_side and not artist_is_id:
        main, *feat = _FEAT.split(artist_side, maxsplit=1)
        artists = split_names(main, no_split)
        if feat:
            featured = split_names(feat[0], no_split)
            rules.append("featured_inline")
        is_mashup = bool(_VS.search(main))
        # The site's byArtist holds canonical names: disambiguated ("Delete (AU)") and spelled
        # right where the visible text lost characters. Use them when they line up one-to-one.
        if artist_raw and artist_raw.upper() != "ID" and main != artist_raw:
            site_main, *site_feat = _FEAT.split(artist_raw, maxsplit=1)
            site_artists = split_names(site_main, no_split)
            if len(site_artists) == len(artists):
                artists = site_artists
                rules.append("site_artist_names")
                if site_feat and len(split_names(site_feat[0], no_split)) == len(featured):
                    featured = split_names(site_feat[0], no_split)
            else:
                warnings.append("artist_raw_mismatch")

    # 4. Title side: version and featured parentheticals.
    base, groups = _trailing_groups(title_side)
    if title_side.rstrip().endswith(")") and not groups:
        warnings.append("unbalanced_parentheses")
    kept: list[str] = []
    version = None  # (index, credit, type)
    for i in range(len(groups) - 1, -1, -1):
        group = groups[i]
        if feat_match := _FEAT_GROUP.match(group):
            featured += split_names(feat_match.group(1), no_split)
            rules.append("featured_group")
            continue
        found = _version_from_group(group, remix_type_raw) if version is None else None
        if found is not None:
            version = (i, *found)
            continue
        if version is not None and _version_from_group(group, None) is not None:
            warnings.append("multiple_versions")
        kept.insert(0, group)
    if remix_type_raw and version is None:
        warnings.append("site_remix_type_not_found")

    title = " ".join([base, *(f"({g})" for g in kept)]).strip() or None
    title_is_id = _is_id(title)
    if title_is_id:
        title = None
    elif title and " x " in title.lower() and (is_mashup or len(artists) > 1):
        is_mashup = True

    version_raw = remixers_text = remix_type = None
    remixers: list[str] = []
    remixer_is_id = False
    if version is not None:
        _, remixers_text, remix_type = version
        version_raw = groups[version[0]]
        rules.append("site_remix_type" if remix_type_raw else "type_keyword")
        remixers_text = re.sub(r"'s$", "", remixers_text or "")
        if _is_id(remixers_text):
            remixer_is_id = True
        else:
            remixers = split_names(remixers_text, no_split)
    kind = _kind(remix_type)
    if kind == "mashup":
        is_mashup = True

    has_hints = bool(artist_raw or remix_type_raw or label_raw)
    confidence = "low" if warnings else ("high" if has_hints else "medium")
    return ParsedTrack(
        artists=artists,
        featured_artists=featured,
        title=title,
        version_raw=version_raw,
        remixers=remixers,
        remix_type=remix_type,
        remix_kind=kind,
        labels=labels,
        artist_is_id=artist_is_id,
        title_is_id=title_is_id,
        remixer_is_id=remixer_is_id,
        is_mashup=is_mashup,
        parse_rules=rules,
        warnings=warnings,
        confidence=confidence,
    )


# ---------------------------------------------------------------- table + command line


def parse_tracklists(tracklists, no_split: tuple[str, ...] | list[str] = ()):
    """The bronze ``tracklists`` view -> one parsed row per track (pandas DataFrame)."""
    import pandas as pd

    def value(v):
        return None if v is None or (isinstance(v, float) and pd.isna(v)) else v

    rows = []
    for r in tracklists.itertuples(index=False):
        parsed = parse_track(
            value(r.track_raw),
            artist_raw=value(r.artist_raw),
            remix_type_raw=value(r.remix_type_raw),
            label_raw=value(r.label_raw),
            no_split=no_split,
        )
        rows.append(
            {
                "set_id": r.set_id,
                "track_position": r.track_position,
                "track_raw": value(r.track_raw),
                "id_status": r.id_status,
                "is_played_with": r.is_played_with,
                **parsed.to_dict(),
                "processor_version": PROCESSOR_VERSION,
            }
        )
    return pd.DataFrame(rows)


def parse_bronze_set_lists(df, no_split: tuple[str, ...] | list[str] = ()):
    """``parse_tracklists`` on ``load_bronze_set_lists`` output (legacy names: ``Artist`` is
    the bronze ``artist_raw``, ``Number`` is ``track_position``)."""
    renamed = df.rename(columns={"Artist": "artist_raw", "Number": "track_position"})
    return parse_tracklists(renamed, no_split)


def main(argv: list[str] | None = None) -> int:
    import argparse

    from src.clean_br_data import load_no_split_names
    from src.scrapers.bronze_store import BronzeStore
    from src.storage import LocalStorage
    from src.utils.data_loading import PATHS

    parser = argparse.ArgumentParser(description="Parse bronze track strings (step 2).")
    parser.add_argument("--platform", default="BoilerRoom")
    parser.add_argument("--site", default="1001tracklists")
    args = parser.parse_args(argv)

    view = BronzeStore(LocalStorage(PATHS.raw.dir)).current_view(args.site, args.platform)
    df = parse_tracklists(view["tracklists"], load_no_split_names())
    out = PATHS.processed.tracks_parsed
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    review = df[df.confidence == "low"]
    review.to_csv(PATHS.processed.tracks_parsed_review, index=False, encoding="utf-8")
    print(f"{len(df)} tracks -> {out}")
    print(f"confidence: {df.confidence.value_counts().to_dict()}")
    print(f"{len(review)} low-confidence rows for review -> {PATHS.processed.tracks_parsed_review}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
