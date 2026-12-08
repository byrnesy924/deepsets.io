import json
import logging
import re
import unicodedata
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
from matplotlib import pyplot as plt
from rapidfuzz import fuzz
from rapidfuzz.process import cdist

from src.utils.data_loading import PATHS, load_raw_tracklists

# TODO - remove "Unreleased" from names and artists

logger = logging.getLogger(__name__)

# Mojibake (UTF-8 bytes read as cp1252, e.g. "FlÃ¼gel") is repaired generically by
# `repair_mojibake_text`. These are the hand fixes it cannot do, applied afterwards:
# - "?" and U+FFFD mean the character was already lost when the scraper cached the page
#   (cp1252 + errors="replace"), so the true name is restored by hand;
# - "μ-Ziq" is what "Î¼-Ziq" repairs to; the project spells it Mu-Ziq.
MOJIBAKE_FIXES: list[tuple[str, str]] = [
    ("?-Ziq", "Mu-Ziq"),
    ("?Ztek", "AZtek"),
    ("?kkord", "Akkord"),
    ("μ-Ziq", "Mu-Ziq"),
    ("CHÅ�OPAK Z SÄ„SIEDÅ¹TWA", "CHŁOPAK Z SĄSIEDZTWA"),
    ("SequÊncia Do BotadÃo", "Sequência Do Botadão"),
]

# cp1252 leaves these five bytes undefined; Python's codec refuses them, so map them through.
_CP1252_UNDEFINED_BYTES = {0x81, 0x8D, 0x8F, 0x90, 0x9D}

# Whole-cell placeholders for an unknown artist/track: "?", "??", "ID", "Id", "id", "Unreleased",
# "Unknown (Artist)", "Various (Artists)", "Untitled", or blank.
# "?ME" and "James iD" are real artists and are deliberately not matched.
UNKNOWN_NAME_PATTERN = (
    r"\s*(?:\?+|id|unreleased|unknown(?:\s+artist)?|various(?:\s+artists)?|untitled)?\s*"
)

# Separators between multiple artists / B2B DJs / collaborators: "&", "and", "b2b", "x", "vs.",
# " + ", "ft."/"feat.", ";" and a spaced " / " (a tight "KI/KI" is one name). Bands whose name
# contains a separator ("Kool & The Gang") must be listed in resources/no_split_names.txt.
NAME_SPLIT_PATTERN = re.compile(
    r"\s*;\s*|\s+/\s+|\s+(?:&|and|b2b|x|vs\.?|\+|ft\.?|feat\.?|featuring)\s+", re.IGNORECASE
)

# Words that describe a version rather than name a remixer: "(Original Mix)", "(Kid Crème Vocal
# Mix)" -> trailing "Vocal" is dropped. A cell made up only of these words is not a remixer.
GENERIC_REMIX_WORDS = (
    "original",
    "extended",
    "radio",
    "club",
    "album",
    "single",
    "short",
    "long",
    "full",
    "main",
    "clean",
    "explicit",
    "vip",
    "vocal",
    "instrumental",
    "acapella",
    "acappella",
    "intro",
    "outro",
    "live",
    "unreleased",
    "dub",
    "remaster",
    "remastered",
)
GENERIC_REMIX_PATTERN = r"\s*(?:(?:" + "|".join(GENERIC_REMIX_WORDS) + r")\s*)+"

# A parenthetical in a track name names a remixer only if it ends in one of these, e.g.
# "(Boys Noize Remix)", "(Paul Mond Flip)". Other parentheticals are subtitles, e.g.
# "(Into Your Hands)".
REMIX_KEYWORD_PATTERN = re.compile(
    r"\b(?:remix|rmx|re-?edit|edit|re-?work|rework|flip|re-?fix|refix|bootleg|mashup|vip|dub"
    r"|version|mix|cut|remaster(?:ed)?)\b",
    re.IGNORECASE,
)
PAREN_GROUP_PATTERN = re.compile(r"\(([^()]*)\)")
FEATURED_PATTERN = re.compile(r"\b(?:ft|feat|featuring)\b\.?\s+(.+)$", re.IGNORECASE)
FEATURED_PAREN_PATTERN = re.compile(r"\(\s*(?:ft|feat|featuring)\b\.?\s+([^()]*)\)", re.IGNORECASE)

# Fuzzy merging runs in tiers (see `clean_data`):
#  1. names equal once case, accents and punctuation are ignored ("JAY-Z" / "Jay Z") always merge;
#  2. other pairs merge only above FUZZY_MATCH_THRESHOLD, and only if both names are long enough
#     (short names differ by one letter all the time);
#  3. pairs above FUZZY_REVIEW_THRESHOLD are saved to FuzzyMatching.csv for manual review, with
#     `never` / `always` overrides in resources/artist_merge_overrides.json.
FUZZY_MATCH_THRESHOLD = 92  # pairs scoring above this are merged
FUZZY_REVIEW_THRESHOLD = 65  # pairs scoring above this are saved for manual review
FUZZY_MIN_NAME_LENGTH = 8
NORMALISED_MIN_KEY_LENGTH = 3  # "A" / "A-" / "A$$" all normalise to "a": too short to trust

ARTIST_COL_REGEX = r"(DJ\d+)|(RemixOrEdit\d+)|(Artist\d+)"
# Featured artists are kept apart from Artist* so the graph and the genre search ignore them.
FEATURED_COL_REGEX = r"Featured\d+"


def identify_remix_or_edit(track_name):
    """Superseded by pandas str functions"""
    regex_get_remix = re.compile(r"\(.*\)")
    return regex_get_remix.findall(track_name)


def regression_check_cleaning(df_start: pd.DataFrame, df_end: pd.DataFrame) -> pd.DataFrame:
    """Finds values that were wiped from the dataframe for human assessment"""
    df_end = df_end[df_start.columns]  # only check matching columns
    condition = df_start.notna() & df_end.isna()
    return df_start.loc[condition.any(axis=1), :]


def load_no_split_names(path: Path | None = None) -> list[str]:
    """Names that must never be split into multiple artists. Lines starting with '#' are ignored."""
    path = path or PATHS.resources.no_split_names
    if not path.exists():
        return []
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def load_merge_overrides(path: Path | None = None) -> pd.DataFrame:
    """Manual fuzzy-merge overrides, read from JSON of the form
    ``{"never": [["Artist A", "Artist B"], ...], "always": [["Artist C", "Artist D"], ...]}``.

    Returns a DataFrame with columns artist_a, artist_b, action (never | always).
    """
    path = path or PATHS.resources.artist_merge_overrides
    columns = ["artist_a", "artist_b", "action"]
    if not path.exists():
        return pd.DataFrame(columns=columns)
    raw = json.loads(path.read_text(encoding="utf-8"))
    unknown_actions = set(raw) - {"never", "always"}
    if unknown_actions:
        raise ValueError(f"Unknown override actions in {path}: {unknown_actions}")
    rows = []
    for action, pairs in raw.items():
        for pair in pairs:
            if len(pair) != 2:
                raise ValueError(f"Override in {path} must be a pair of names, got {pair}")
            rows.append((pair[0], pair[1], action))
    return pd.DataFrame(rows, columns=columns)


def repair_mojibake_text(text):
    """Undo UTF-8 text that was decoded as cp1252 ("FlÃ¼gel" -> "Flügel").

    Returns the input unchanged when it is not mojibake ("Âme", "Beyoncé", "Ø [Phase]" all fail
    the UTF-8 decode) or when a character was already lost (U+FFFD).
    """
    if not isinstance(text, str) or text.isascii():
        return text
    raw = bytearray()
    for char in text:
        try:
            raw += char.encode("cp1252")
        except UnicodeEncodeError:
            if ord(char) not in _CP1252_UNDEFINED_BYTES:
                return text
            raw.append(ord(char))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return text


def fix_mojibake(series: pd.Series) -> pd.Series:
    if series.isna().all():
        return series
    series = series.map(repair_mojibake_text)
    for broken, fixed in MOJIBAKE_FIXES:
        series = series.str.replace(broken, fixed, regex=False)
    return series


def extract_featured(track_name) -> str | float:
    """Featured artists from a raw track name: "A ft. B & C - Title" and "Title (feat. B)"."""
    if not isinstance(track_name, str):
        return np.nan
    found = []
    head = re.match(r"^(.*?)\s+-\s", track_name)  # the "Artist ft. X" part before the title
    if head and (match := FEATURED_PATTERN.search(head.group(1))):
        found.append(match.group(1).strip())
    found += [m.strip() for m in FEATURED_PAREN_PATTERN.findall(track_name)]
    found = [name for name in found if name]
    return " & ".join(found) if found else np.nan


def _clean_remixer_text(text: str) -> str:
    """Remixer name from the text before a remix keyword ("Mark Broom's" -> "Mark Broom")."""
    text = re.sub(r"\bunreleased\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" -–,;:")
    text = re.sub(r"['’]s$", "", text)
    tokens = text.split()
    while tokens and (
        tokens[-1].lower() in GENERIC_REMIX_WORDS or re.fullmatch(r"(?:19|20)\d{2}", tokens[-1])
    ):
        tokens.pop()  # "Kid Crème Vocal" -> "Kid Crème"; "2009" (from "2009 Remaster") -> nothing
    text = " ".join(tokens)
    return text if re.search(r"[^\W\d_]", text) else ""  # needs at least one letter


def extract_remixers(track_name) -> str | float:
    """Remixers named in a track's parentheticals, joined with " & " (split into columns later).

    Only parentheticals ending in a remix keyword count; subtitles like "(Into Your Hands)" and
    version labels like "(Live)" or "(Original Mix)" give nothing.
    """
    if not isinstance(track_name, str):
        return np.nan
    found = []
    for group in PAREN_GROUP_PATTERN.findall(track_name):
        keyword = REMIX_KEYWORD_PATTERN.search(group)
        if keyword and (who := _clean_remixer_text(group[: keyword.start()])):
            found.append(who)
    return " & ".join(found) if found else np.nan


def null_unknown_names(series: pd.Series) -> pd.Series:
    """Replace whole-cell unknown placeholders (?, ID, blank) with NaN."""
    if series.isna().all():
        return series
    is_unknown = series.str.fullmatch(UNKNOWN_NAME_PATTERN, case=False)
    return series.mask(is_unknown.fillna(False).astype(bool))


def null_generic_remix_words(series: pd.Series) -> pd.Series:
    """Replace RemixOrEdit leftovers like "Original" or "Extended Club" with NaN."""
    if series.isna().all():
        return series
    is_generic = series.str.fullmatch(GENERIC_REMIX_PATTERN, case=False)
    return series.mask(is_generic.fillna(False).astype(bool))


def split_names(series: pd.Series, prefix: str, no_split: list[str] = ()) -> pd.DataFrame:
    """Split collabs/B2Bs into columns prefix0, prefix1, ... leaving `no_split` names intact."""
    if series.isna().all():
        return pd.DataFrame({f"{prefix}0": pd.Series(np.nan, index=series.index, dtype=object)})
    protected = series.copy()
    tokens = {}
    for i, name in enumerate(no_split):
        token = f"NOSPLIT{i}TOKEN"
        tokens[token] = name
        protected = protected.str.replace(re.escape(name), token, case=False, regex=True)

    parts = protected.str.split(NAME_SPLIT_PATTERN, expand=True, regex=True)
    for col in parts.columns:
        if parts[col].isna().all():
            continue
        parts[col] = parts[col].str.strip().str.replace(r"\s+", " ", regex=True)
        for token, name in tokens.items():
            parts[col] = parts[col].str.replace(token, name, regex=False)
    parts.columns = [f"{prefix}{i}" for i in range(parts.shape[1])]
    return parts


def score_artist_pairs(
    names: list[str], review_threshold: float = FUZZY_REVIEW_THRESHOLD, chunk_size: int = 1000
) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    """Case-insensitive fuzz.ratio over every unique pair of names, computed in chunks.

    Returns pairs scoring above `review_threshold`, plus a 30-bin histogram (counts, bin edges)
    over all unique pairs.
    """
    names_arr = np.asarray(names, dtype=object)
    lowered = [name.lower() for name in names]
    bin_edges = np.linspace(0, 100, 31)
    hist = np.zeros(30, dtype=np.int64)
    pair_frames = []

    for start in range(0, len(lowered), chunk_size):
        chunk = lowered[start : start + chunk_size]
        scores = cdist(chunk, lowered, scorer=fuzz.ratio, dtype=np.float32, workers=-1)
        row_ids = np.arange(start, start + len(chunk))[:, None]
        upper = (
            np.arange(len(lowered))[None, :] > row_ids
        )  # each unordered pair once, no self pairs
        hist += np.histogram(scores[upper], bins=bin_edges)[0]

        i, j = np.nonzero(upper & (scores > review_threshold))
        pair_frames.append(
            pd.DataFrame(
                {
                    "Artist1": names_arr[i + start],
                    "Artist2": names_arr[j],
                    "StringSimilarity": scores[i, j],
                }
            )
        )

    pairs = (
        pd.concat(pair_frames, ignore_index=True)
        if pair_frames
        else pd.DataFrame(columns=["Artist1", "Artist2", "StringSimilarity"])
    )
    return pairs, hist, bin_edges


def normalise_name(name: str) -> str:
    """Case, accent and punctuation-insensitive key: "JAY-Z" / "Jay Z" -> "jayz"."""
    decomposed = unicodedata.normalize("NFKD", name)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", stripped.casefold())


def normalised_equal_pairs(names: list[str], min_key_length: int = NORMALISED_MIN_KEY_LENGTH):
    """Tier 1 of the merge: names that differ only in case, accents, spacing or punctuation.

    Returned as `always` overrides (columns artist_a, artist_b, action). Keys shorter than
    `min_key_length` are skipped: "A", "A-" and "A$$" are different artists.
    """
    by_key: dict[str, list[str]] = {}
    for name in names:
        key = normalise_name(name)
        if len(key) >= min_key_length:
            by_key.setdefault(key, []).append(name)
    rows = [(group[0], other, "always") for group in by_key.values() for other in group[1:]]
    return pd.DataFrame(rows, columns=["artist_a", "artist_b", "action"])


def build_merge_map(
    pairs: pd.DataFrame,
    name_counts: pd.Series,
    threshold: float = FUZZY_MATCH_THRESHOLD,
    overrides: pd.DataFrame | None = None,
    min_length: int = 0,
) -> dict[str, str]:
    """Cluster similar names (connected components) and map each to its cluster's canonical name.

    Canonical name = most frequent spelling in the cluster. Ties prefer the spelling with more
    accented characters ("Âme" over "Ame"), then alphabetical order.
    A scored pair is linked when it scores above `threshold` and both names have at least
    `min_length` characters. Overrides: `never` removes the direct link between two names;
    `always` adds one regardless of score or length.
    """
    parent: dict[str, str] = {}

    def find(name: str) -> str:
        parent.setdefault(name, name)
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    def union(a: str, b: str) -> None:
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    never, always = set(), []
    if overrides is not None:
        for a, b, action in overrides[["artist_a", "artist_b", "action"]].itertuples(index=False):
            if action == "never":
                never.add(frozenset((a, b)))
            else:
                always.append((a, b))

    links = pairs.loc[pairs["StringSimilarity"] > threshold, ["Artist1", "Artist2"]]
    for a, b in links.itertuples(index=False):
        if frozenset((a, b)) not in never and min(len(a), len(b)) >= min_length:
            union(a, b)
    for a, b in always:
        union(a, b)

    for pair in never:
        if len(pair) != 2:
            continue
        a, b = tuple(pair)
        if a in parent and b in parent and find(a) == find(b):
            logger.warning(f"'{a}' and '{b}' are never-merge but are linked via other names")

    clusters: dict[str, list[str]] = {}
    for name in parent:
        clusters.setdefault(find(name), []).append(name)

    merge_map = {}
    for members in clusters.values():
        canonical = min(
            members,
            key=lambda n: (-name_counts.get(n, 0), -sum(not c.isascii() for c in n), n),
        )
        merge_map.update({m: canonical for m in members if m != canonical})
    return merge_map


def _plot_histograms(
    pairs: pd.DataFrame, hist: np.ndarray, bin_edges: np.ndarray, save_visualisation: bool
) -> None:
    fig, ax = plt.subplots(figsize=(40, 40))
    ax.stairs(hist, bin_edges, fill=True)
    ax.axvline(FUZZY_MATCH_THRESHOLD, color="red", linestyle="--", linewidth=2)
    ax.set_title("Histogram of Values")
    ax.set_yscale("log")  # to try elucidate the tail
    ax.set_xlabel("Value")
    ax.set_ylabel("Frequency")
    plt.show()
    if save_visualisation:
        fig.savefig(PATHS.images.similarity_histogram)

    fig_tail, ax_tail = plt.subplots(figsize=(40, 40))
    ax_tail.axvline(FUZZY_MATCH_THRESHOLD, color="red", linestyle="--", linewidth=2)
    ax_tail.set_title("Tail of Histogram of Values")
    ax_tail.set_yscale("log")
    ax_tail.set_xlabel("Value")
    ax_tail.set_ylabel("Frequency")
    pairs["StringSimilarity"].hist(ax=ax_tail, bins=30)
    plt.show()
    if save_visualisation:
        fig_tail.savefig(PATHS.images.similarity_histogram_tail)


PARSED_KEYS = ["set_id", "track_position"]
FRAME_KEYS = ["set_id", "Number"]  # the same keys, legacy names
PARSED_TRUSTED = ("high", "medium")  # low-confidence parses keep the regex path
FEATURED_SEP = " | "  # FeaturedArtists holds every "ft." name, for display only (not a node)


def _as_list(value) -> list:
    """A list cell (list, numpy array from parquet) as a list; missing -> []."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return []
    return list(value)


def _unique(*cells) -> list[str]:
    """The names of every cell, in order, without blanks or repeats."""
    seen = []
    for name in (n for cell in cells for n in _as_list(cell)):
        if name and name not in seen:
            seen.append(name)
    return seen


def _fill_name_columns(df: pd.DataFrame, prefix: str, mask: pd.Series, lists: pd.Series) -> None:
    """Overwrite ``prefix0..N`` on the ``mask`` rows with each row's names (NaN past the end)."""
    width = max([len(v) for v in lists[mask]] or [0])
    existing = df.filter(regex=rf"^{prefix}\d+$").shape[1]
    for i in range(max(width, existing)):
        col = f"{prefix}{i}"
        if col not in df.columns:
            df[col] = pd.Series(np.nan, index=df.index, dtype="object")
        df.loc[mask, col] = [v[i] if i < len(v) else np.nan for v in lists[mask]]


def apply_parsed_tracks(df: pd.DataFrame, parsed: pd.DataFrame) -> pd.DataFrame:
    """Use the track processor's output (``src.scrapers.track_parser``) where it is trusted.

    ``df`` is the clean job's frame after the regex split; it needs ``set_id`` (bronze input)
    and ``Number`` (the bronze ``track_position``). For rows with a high/medium parse, the
    artist columns (main artists only), the remixer columns and ``TrackName`` (title plus its
    version) come from the parse, which reads the site's own artist links instead of splitting
    on "&". Other rows keep the regex result.

    Adds ``FeaturedArtists`` (the "ft." names joined by ``FEATURED_SEP``; NaN if none). They
    are not artist columns, so they never become graph nodes or edges, but they stay on the
    row for display (e.g. an edge's track details). Adds ``track_parse_confidence`` (NaN
    where the parse wasn't used).
    """
    if not set(FRAME_KEYS) <= set(df.columns) or parsed is None or parsed.empty:
        return df
    trusted = parsed[parsed["confidence"].isin(PARSED_TRUSTED)].drop_duplicates(PARSED_KEYS)
    cols = ["title", "version_raw", "artists", "featured_artists", "remixers", "confidence"]
    keyed = (
        df[FRAME_KEYS]
        .astype({"Number": "int64"})
        .merge(trusted[PARSED_KEYS + cols], how="left", left_on=FRAME_KEYS, right_on=PARSED_KEYS)
    )
    keyed.index = df.index  # a left merge on unique keys keeps df's row order
    mask = keyed["confidence"].notna()
    if not mask.any():
        return df

    df = df.copy()
    artists = keyed["artists"].map(_unique)
    featured = pd.Series(
        [
            [n for n in _unique(f) if n not in a]
            for a, f in zip(artists, keyed["featured_artists"], strict=True)
        ],
        index=df.index,
    )
    remixers = keyed["remixers"].map(_unique)
    _fill_name_columns(df, "Artist", mask, artists)
    _fill_name_columns(df, "RemixOrEdit", mask, remixers)
    version = keyed["version_raw"].fillna("")
    title = keyed["title"].where(version == "", keyed["title"] + " (" + version + ")")
    df.loc[mask, "TrackName"] = title[mask]
    df.loc[mask, "RemixOrEdit"] = remixers[mask].map(lambda r: " & ".join(r) if r else np.nan)
    df["FeaturedArtists"] = featured.map(lambda f: FEATURED_SEP.join(f) if f else np.nan)
    df["FeaturedArtists"] = df["FeaturedArtists"].where(mask)
    df["track_parse_confidence"] = keyed["confidence"]
    return df


def clean_data(
    df: pd.DataFrame,
    save_visualisation: bool = True,
    no_split_names: list[str] | None = None,
    merge_overrides: pd.DataFrame | None = None,
    parsed_tracks: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Clean the raw set lists. With ``parsed_tracks`` (the track processor's output, keyed
    ``set_id`` + ``track_position``), trusted parses replace the regex artist / remixer split;
    see ``apply_parsed_tracks``."""
    # Work on a copy with a clean index (main.py concatenates per-set frames, which repeats index
    # values and would make the column merges below multiply rows).
    df = df.reset_index(drop=True).copy()
    raw_df = df.copy()
    no_split_names = load_no_split_names() if no_split_names is None else no_split_names
    merge_overrides = load_merge_overrides() if merge_overrides is None else merge_overrides

    # Repair encoding first, so the featured/remixer names and the fuzzy merge see real names
    for col in ("Artist", "DJ", "TrackName"):
        df[col] = fix_mojibake(df[col])

    # "Artist ft. X - Title": X is only in the raw track name, so read it before it's stripped
    df["Featured"] = df["TrackName"].map(extract_featured).astype(object)

    # Remove artist from the track name - regex remove everything before "\-"
    df["TrackName"] = df["TrackName"].str.replace(r".*\-\s", "", regex=True)
    df["TrackName"] = df["TrackName"].str.strip()
    df["TrackName"] = df["TrackName"].str.replace(r"\s+", " ", regex=True)
    df["TrackName"] = df["TrackName"].str.replace(
        r"\s*\(\s*unreleased\s*\)", "", case=False, regex=True
    )
    # From here we don't really care about the track name except to search beatport.

    df["RemixOrEdit"] = null_generic_remix_words(
        df["TrackName"].map(extract_remixers).astype(object)
    )

    # Split collabs, B2Bs, featured artists and multiple remixers into numbered columns
    df = pd.concat(
        [
            df,
            split_names(df["Artist"], "Artist", no_split_names),
            split_names(df["DJ"], "DJ", no_split_names),
            split_names(df["RemixOrEdit"], "RemixOrEdit", no_split_names),
            split_names(df["Featured"], "Featured", no_split_names),
        ],
        axis=1,
    )
    if parsed_tracks is not None:
        df = apply_parsed_tracks(df, parsed_tracks)
        used = int(df.get("track_parse_confidence", pd.Series(dtype=object)).notna().sum())
        print(f"Track processor used for {used}/{len(df)} rows; the rest use the regex split.")

    # Unknown artists/tracks become NaN so they never form a node
    name_cols = [
        "Artist",
        "DJ",
        "TrackName",
        "RemixOrEdit",
        "Featured",
        *df.filter(regex=ARTIST_COL_REGEX),
        *df.filter(regex=FEATURED_COL_REGEX),
    ]
    for col in name_cols:
        df[col] = null_unknown_names(df[col])

    wiped = regression_check_cleaning(df_start=raw_df, df_end=df)
    print(f"{len(wiped)} rows lost at least one value during cleaning, e.g.:\n{wiped.head(10)}")
    df.to_csv(PATHS.processed.preprocessed_br_data, encoding="utf-8")

    # Fuzzy matching of artist names. This is a static, point-in-time dataset, so score every
    # pair, choose a cutoff by inspecting the distribution, and merge clusters above it.
    artist_cols = [*df.filter(regex=ARTIST_COL_REGEX), *df.filter(regex=FEATURED_COL_REGEX)]
    start = perf_counter()
    name_counts = pd.concat([df[col] for col in artist_cols]).value_counts()
    names = name_counts.index.tolist()
    pairs, hist, bin_edges = score_artist_pairs(names)
    print(f"Took {(perf_counter() - start) / 60:.2f}mins to do string similarity.")

    _plot_histograms(pairs, hist, bin_edges, save_visualisation)
    pairs.to_csv(PATHS.processed.fuzzy_matching, index=False)

    # Tier 1: names equal once case/accents/punctuation are ignored always merge, unless vetoed
    vetoed = {
        frozenset((a, b))
        for a, b, action in merge_overrides[["artist_a", "artist_b", "action"]].itertuples(
            index=False
        )
        if action == "never"
    }
    exact = normalised_equal_pairs(names)
    allowed = [
        frozenset((a, b)) not in vetoed for a, b in zip(exact.artist_a, exact.artist_b, strict=True)
    ]
    exact = exact[allowed]
    print(f"{len(exact)} spellings differ only in case, accents or punctuation.")
    overrides_all = pd.concat([merge_overrides, exact], ignore_index=True)

    # Tier 2: close fuzzy matches between longer names. The rest is in the review file.
    merge_map = build_merge_map(
        pairs, name_counts, overrides=overrides_all, min_length=FUZZY_MIN_NAME_LENGTH
    )
    print(f"Merging {len(merge_map)} artist spellings into canonical names.")
    for col in artist_cols:
        df[col] = df[col].replace(merge_map)

    print(f"Took {(perf_counter() - start) / 60:.2f}mins to do all of artist fuzzy matching.")
    return df


if __name__ == "__main__":
    raw_df = load_raw_tracklists()
    final_df = clean_data(raw_df, save_visualisation=True)

    final_df.to_csv(PATHS.processed.cleaned_boiler_room_data_csv, encoding="utf-8", index=False)
    final_df.to_parquet(PATHS.processed.cleaned_boiler_room_data_parquet, index=False)
    # number of missing genres - whether it is worth getting these from the beatport API
    print(final_df.isna().sum())
