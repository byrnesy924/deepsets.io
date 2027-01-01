"""Genres joined onto the silver track and set tables, and the silver artist table.

    uv run python -m src.enrichment.genre_tables              # latest track + sets runs
    uv run python -m src.enrichment.genre_tables --dry-run    # build and print a summary only

Genres come at three levels and every level is joined onto every table (docs/enrichment_design.md):

=========  ==============================  ==========================================
level      source                          where it comes from
=========  ==============================  ==========================================
track      ``1001`` (the site's label)     track table ``Genre``
track      ``discogs`` (release tags)      ``src.enrichment.discogs`` lookups
set        ``1001`` (the set page's tags)  ``sets_table.genres`` (``|``-joined)
artist     ``spotify``                     ``src.enrichment.spotify`` lookups
=========  ==============================  ==========================================

A table carries the tags at its own level as they are, and the other levels **counted**
(``[{"tag", "n"}]``, most frequent first), so a reader sees how much evidence there is. Tags are
lower-cased and trimmed, never mapped or merged across sources. The clean job's tables are not
changed: the results are three new silver tables, each its own run::

    silver/cleaned_br_data_genres/run=<runId>/   the track table + genre columns
    silver/sets_table_genres/run=<runId>/        the sets table + genre columns
    silver/artist_table/run=<runId>/             one row per artist, remixer and DJ

Each manifest's ``inputs`` names the track and sets runs it was built from.
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path

import pandas as pd

from src import silver, silver_sets
from src.silver_quality import _result
from src.utils.data_loading import PATHS

TRACKS_TABLE = "cleaned_br_data_genres"
SETS_TABLE = "sets_table_genres"
ARTIST_TABLE = "artist_table"

_ARTIST = re.compile(r"^Artist\d+$")
_REMIXER = re.compile(r"^RemixOrEdit\d+$")
_DJ = re.compile(r"^DJ\d+$")

TRACK_COLUMNS = (
    "genre_1001",
    "set_genres_1001",
    "artist_genres_spotify",
    "genres_discogs",
    "styles_discogs",
)
SET_COLUMNS = (
    "track_genre_counts_1001",
    "artist_genre_counts_spotify",
    "dj_genres_spotify",
    "track_genre_counts_discogs",
    "track_style_counts_discogs",
)
ARTIST_COLUMNS = (
    "artist",
    "roles",
    "track_count",
    "play_count",
    "set_count",
    "first_set_date",
    "last_set_date",
    "spotify_artist_id",
    "spotify_name",
    "spotify_match_method",
    "genres_spotify",
    "track_genre_counts_1001",
    "track_set_genre_counts_1001",
    "played_genre_counts_1001",
    "set_genre_counts_1001",
    "track_genre_counts_discogs",
    "track_style_counts_discogs",
    "played_genre_counts_discogs",
    "played_style_counts_discogs",
)

EMPTY = ([], [])  # (genres, styles) for a track Discogs did not match


# --- Helpers --------------------------------------------------------------------------------


def tag(value: object) -> str | None:
    """A tag as stored: trimmed, lower case; None for blanks."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip().lower()
    return text or None


def split_tags(value: object, sep: str = "|") -> list[str]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return []
    return list(dict.fromkeys(t for part in str(value).split(sep) if (t := tag(part))))


def counts(tags: Iterable[str]) -> list[dict]:
    """``[{"tag", "n"}]``, most frequent first, then by tag."""
    return [
        {"tag": t, "n": n} for t, n in sorted(Counter(tags).items(), key=lambda x: (-x[1], x[0]))
    ]


def _cols(df: pd.DataFrame, pattern: re.Pattern) -> list[str]:
    return sorted(
        (c for c in df.columns if pattern.match(c)), key=lambda c: int(re.sub(r"\D", "", c))
    )


def _names(row: pd.Series, cols: list[str]) -> list[str]:
    return list(
        dict.fromkeys(str(row[c]).strip() for c in cols if pd.notna(row[c]) and str(row[c]).strip())
    )


def _union(lists: Iterable[list[str]]) -> list[str]:
    return list(dict.fromkeys(t for ts in lists for t in ts))


def spotify_genres(lookups: pd.DataFrame) -> dict[str, list[str]]:
    """Cleaned artist name -> Spotify genres, for matched lookups (empty list kept)."""
    if lookups is None or lookups.empty:
        return {}
    matched = lookups[lookups["status"] == "matched"]
    return {r.artist: [t for g in r.genres if (t := tag(g))] for r in matched.itertuples()}


def discogs_tags(lookups: pd.DataFrame | None) -> dict[str, tuple[list[str], list[str]]]:
    """Track key (``Artist - TrackName``) -> (genres, styles), for matched Discogs lookups."""
    if lookups is None or lookups.empty:
        return {}
    matched = lookups[lookups["status"] == "matched"]
    return {
        r.track_key: (
            [t for g in r.genres if (t := tag(g))],
            [t for g in r.styles if (t := tag(g))],
        )
        for r in matched.itertuples()
    }


def _track_key(row: pd.Series) -> str | None:
    """As ``src.enrichment.discogs.track_key``: ``Artist - TrackName``, trimmed."""
    artist, track = row.get("Artist"), row.get("TrackName")
    if pd.isna(artist) or pd.isna(track) or not str(artist).strip() or not str(track).strip():
        return None
    return f"{str(artist).strip()} - {str(track).strip()}"


def _set_genres(sets: pd.DataFrame | None) -> dict[str, list[str]]:
    if sets is None or sets.empty:
        return {}
    return {r.set_id: split_tags(r.genres) for r in sets.itertuples()}


# --- Tracks ---------------------------------------------------------------------------------


def enrich_tracks(
    tracks: pd.DataFrame,
    sets: pd.DataFrame | None,
    spotify: Mapping[str, list[str]],
    discogs: Mapping[str, tuple[list[str], list[str]]] | None = None,
) -> pd.DataFrame:
    """The track table plus ``genre_1001`` (the row's own label), ``set_genres_1001`` (its
    set's tags; empty without ``set_id``) and ``artist_genres_spotify`` (the union over the
    credited artists and remixers, in credit order); ``genres_discogs`` / ``styles_discogs``
    are the matched release's."""
    out = tracks.copy()
    discogs = discogs or {}
    credited = _cols(out, _ARTIST) + _cols(out, _REMIXER)
    by_set = _set_genres(sets)
    out["genre_1001"] = out["Genre"].map(tag) if "Genre" in out else None
    if "set_id" in out:
        out["set_genres_1001"] = out["set_id"].map(lambda s: list(by_set.get(s, [])))
    else:
        out["set_genres_1001"] = [[] for _ in range(len(out))]
    out["artist_genres_spotify"] = [
        _union(spotify.get(n, []) for n in _names(row, credited)) for _, row in out.iterrows()
    ]
    found = [discogs.get(_track_key(row), EMPTY) for _, row in out.iterrows()]
    out["genres_discogs"] = [list(g) for g, _ in found]
    out["styles_discogs"] = [list(st) for _, st in found]
    return out


# --- Sets -----------------------------------------------------------------------------------


def enrich_sets(
    sets: pd.DataFrame,
    tracks: pd.DataFrame,
    spotify: Mapping[str, list[str]],
    discogs: Mapping[str, tuple[list[str], list[str]]] | None = None,
) -> pd.DataFrame:
    """The sets table plus ``track_genre_counts_1001`` (the labels of its tracks),
    ``artist_genre_counts_spotify`` (the genres of each credited artist, per track played) and
    ``dj_genres_spotify`` (the union over the set's DJs), and Discogs genre and style counts
    over its tracks."""
    out = sets.copy()
    discogs = discogs or {}
    dg_genres: dict[str, list[str]] = {}
    dg_styles: dict[str, list[str]] = {}
    credited = _cols(tracks, _ARTIST) + _cols(tracks, _REMIXER)
    track_tags: dict[str, list[str]] = {}
    artist_tags: dict[str, list[str]] = {}
    for _, row in tracks.iterrows():
        sid = row.get("set_id")
        if pd.isna(sid):
            continue
        if t := tag(row.get("Genre")):
            track_tags.setdefault(sid, []).append(t)
        play = _union(spotify.get(n, []) for n in _names(row, credited))
        artist_tags.setdefault(sid, []).extend(play)
        g, st = discogs.get(_track_key(row), EMPTY)
        dg_genres.setdefault(sid, []).extend(g)
        dg_styles.setdefault(sid, []).extend(st)
    djs = _cols(out, _DJ)
    out["track_genre_counts_1001"] = out["set_id"].map(lambda s: counts(track_tags.get(s, [])))
    out["artist_genre_counts_spotify"] = out["set_id"].map(lambda s: counts(artist_tags.get(s, [])))
    out["dj_genres_spotify"] = [
        _union(spotify.get(n, []) for n in _names(row, djs)) for _, row in out.iterrows()
    ]
    out["track_genre_counts_discogs"] = out["set_id"].map(lambda s: counts(dg_genres.get(s, [])))
    out["track_style_counts_discogs"] = out["set_id"].map(lambda s: counts(dg_styles.get(s, [])))
    return out


# --- Artists --------------------------------------------------------------------------------


def build_artist_table(
    tracks: pd.DataFrame,
    sets: pd.DataFrame | None,
    lookups: pd.DataFrame | None,
    discogs: Mapping[str, tuple[list[str], list[str]]] | None = None,
) -> pd.DataFrame:
    """One row per name in ``Artist0..n``, ``RemixOrEdit0..n`` and ``DJ0..n``.

    - ``track_genre_counts_1001``: labels over plays of the tracks they made or remixed;
      ``track_set_genre_counts_1001``: the tags of the sets those plays were in.
    - ``played_genre_counts_1001``: labels of the tracks they played as DJ;
      ``set_genre_counts_1001``: the tags of the sets they played.
    - ``genres_spotify``: their own Spotify genres.
    - ``track_*_counts_discogs`` / ``played_*_counts_discogs``: Discogs genres and styles over
      the same plays as the 1001tracklists counts.
    """
    discogs = discogs or {}
    dg: dict[str, dict[str, list[str]]] = {}  # column -> name -> tags
    artist_cols, remix_cols, dj_cols = (_cols(tracks, p) for p in (_ARTIST, _REMIXER, _DJ))
    by_set = _set_genres(sets)
    has_sets = "set_id" in tracks
    roles: dict[str, set[str]] = {}
    made_tracks: dict[str, set[str]] = {}
    made_plays: Counter = Counter()
    made_tags: dict[str, list[str]] = {}
    made_set_tags: dict[str, list[str]] = {}
    played_tags: dict[str, list[str]] = {}
    dj_sets: dict[str, dict[str, object]] = {}  # name -> {set key: date}

    for _, row in tracks.iterrows():
        label = tag(row.get("Genre"))
        sid = row.get("set_id") if has_sets else None
        set_key = sid if has_sets and pd.notna(sid) else f"{row.get('DJ')}|{row.get('Date')}"
        track_key = _track_key(row) or f"{row.get('Artist')} - {row.get('TrackName')}"
        d_genres, d_styles = discogs.get(_track_key(row), EMPTY)
        for role, cols in (("artist", artist_cols), ("remixer", remix_cols)):
            for name in _names(row, cols):
                roles.setdefault(name, set()).add(role)
        for name in _names(row, artist_cols + remix_cols):
            made_tracks.setdefault(name, set()).add(track_key)
            made_plays[name] += 1
            if label:
                made_tags.setdefault(name, []).append(label)
            made_set_tags.setdefault(name, []).extend(by_set.get(set_key, []))
            dg.setdefault("track_genre_counts_discogs", {}).setdefault(name, []).extend(d_genres)
            dg.setdefault("track_style_counts_discogs", {}).setdefault(name, []).extend(d_styles)
        for name in _names(row, dj_cols):
            roles.setdefault(name, set()).add("dj")
            dj_sets.setdefault(name, {})[set_key] = row.get("Date")
            if label:
                played_tags.setdefault(name, []).append(label)
            dg.setdefault("played_genre_counts_discogs", {}).setdefault(name, []).extend(d_genres)
            dg.setdefault("played_style_counts_discogs", {}).setdefault(name, []).extend(d_styles)

    found = {}
    if lookups is not None and not lookups.empty:
        found = {r.artist: r for r in lookups.itertuples() if r.status == "matched"}

    rows = []
    for name in sorted(roles):
        played = dj_sets.get(name, {})
        dates = sorted(str(d) for d in played.values() if pd.notna(d))
        lk = found.get(name)
        rows.append(
            {
                "artist": name,
                "roles": sorted(roles[name]),
                "track_count": len(made_tracks.get(name, ())),
                "play_count": made_plays[name],
                "set_count": len(played),
                "first_set_date": dates[0] if dates else None,
                "last_set_date": dates[-1] if dates else None,
                "spotify_artist_id": lk.spotify_artist_id if lk else None,
                "spotify_name": lk.spotify_name if lk else None,
                "spotify_match_method": lk.match_method if lk else None,
                "genres_spotify": [t for g in lk.genres if (t := tag(g))] if lk else [],
                "track_genre_counts_1001": counts(made_tags.get(name, [])),
                "track_set_genre_counts_1001": counts(made_set_tags.get(name, [])),
                "played_genre_counts_1001": counts(played_tags.get(name, [])),
                "set_genre_counts_1001": counts(t for k in played for t in by_set.get(k, [])),
                **{col: counts(dg.get(col, {}).get(name, [])) for col in ARTIST_COLUMNS[-4:]},
            }
        )
    return pd.DataFrame(rows, columns=list(ARTIST_COLUMNS))


# --- Quality --------------------------------------------------------------------------------


def _check(required: Iterable[str], key: str | None):
    def check(df: pd.DataFrame, previous_rows: int | None = None) -> list[dict]:
        missing = [c for c in required if c not in df.columns]
        results = [_result("required_columns", "critical", not missing, missing)]
        if key and key in df:
            dups = int(df[key].duplicated().sum())
            results.append(_result(f"unique_{key}", "critical", dups == 0, dups, 0))
        return results

    return check


def artist_quality(df: pd.DataFrame, previous_rows: int | None = None) -> list[dict]:
    results = _check(ARTIST_COLUMNS, "artist")(df, previous_rows)
    blank = int(df["artist"].isna().sum() + (df["artist"].astype(str).str.strip() == "").sum())
    results.append(_result("artist_not_blank", "critical", blank == 0, blank, 0))
    if len(df):
        share = float((df["genres_spotify"].map(len) > 0).mean())
        results.append(
            _result("spotify_genre_coverage", "warning", share >= 0.3, round(share, 3), 0.3)
        )
    return results


# --- Run ------------------------------------------------------------------------------------


def build_all(
    tracks: pd.DataFrame,
    sets: pd.DataFrame | None,
    lookups: pd.DataFrame | None,
    discogs_lookups: pd.DataFrame | None = None,
) -> dict[str, pd.DataFrame]:
    """The three tables from the silver track and sets tables, the Spotify artist lookups and
    the Discogs track lookups (either may be missing or empty)."""
    spotify = spotify_genres(lookups)
    discogs = discogs_tags(discogs_lookups)
    out = {
        TRACKS_TABLE: enrich_tracks(tracks, sets, spotify, discogs),
        ARTIST_TABLE: build_artist_table(tracks, sets, lookups, discogs),
    }
    if sets is not None:
        out[SETS_TABLE] = enrich_sets(sets, tracks, spotify, discogs)
    return out


def write_all(
    tables: dict[str, pd.DataFrame], inputs: list, root: Path = silver.DEFAULT_ROOT
) -> dict[str, tuple[silver.SilverRun, bool]]:
    checks = {
        TRACKS_TABLE: _check(TRACK_COLUMNS, None),
        SETS_TABLE: _check(SET_COLUMNS, "set_id"),
        ARTIST_TABLE: artist_quality,
    }
    return {
        name: silver.write_silver_run(
            df, inputs=inputs, root=root, table=name, quality_check=checks[name]
        )
        for name, df in tables.items()
    }


def summary(tables: dict[str, pd.DataFrame]) -> str:
    t = tables[TRACKS_TABLE]
    a = tables[ARTIST_TABLE]
    lines = [
        f"tracks: {len(t)} rows; 1001 label {t['genre_1001'].notna().mean():.0%}, "
        f"set tags {(t['set_genres_1001'].map(len) > 0).mean():.0%}, "
        f"spotify artist genres {(t['artist_genres_spotify'].map(len) > 0).mean():.0%}, "
        f"discogs styles {(t['styles_discogs'].map(len) > 0).mean():.0%}",
        f"artists: {len(a)}; spotify genres {(a['genres_spotify'].map(len) > 0).mean():.0%}, "
        f"any 1001 track label {(a['track_genre_counts_1001'].map(len) > 0).mean():.0%}",
    ]
    if SETS_TABLE in tables:
        s = tables[SETS_TABLE]
        lines.append(
            f"sets: {len(s)}; own tags {(s['genres'].fillna('') != '').mean():.0%}, "
            f"track labels {(s['track_genre_counts_1001'].map(len) > 0).mean():.0%}"
        )
    return "\n".join(lines)


def _load_lookups() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(Spotify artist lookups, Discogs track lookups) from local bronze."""
    from src.enrichment.discogs import load_track_lookups
    from src.enrichment.spotify import load_artist_lookups
    from src.storage import LocalStorage

    storage = LocalStorage(PATHS.raw.dir)
    return load_artist_lookups(storage), load_track_lookups(storage)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tracks-run", help="track table run id (default: latest)")
    parser.add_argument("--sets-run", help="sets table run id (default: latest)")
    parser.add_argument("--dry-run", action="store_true", help="build and summarise; write nothing")
    args = parser.parse_args(argv)

    t_run = (
        silver.get_silver_run(args.tracks_run) if args.tracks_run else silver.latest_silver_run()
    )
    if t_run is None:
        raise SystemExit("no track table run: build silver first")
    if args.sets_run:
        s_run = silver.get_silver_run(args.sets_run, table=silver_sets.TABLE)
    else:
        s_run = silver.latest_silver_run(table=silver_sets.TABLE)
    tracks = pd.read_parquet(t_run.data_path)
    sets = pd.read_parquet(s_run.data_path) if s_run else None
    if sets is not None and "set_id" in tracks:
        stray = set(sets["set_id"]) - set(tracks["set_id"].dropna())
        if stray:
            raise SystemExit(
                f"sets run {s_run.run_id} has {len(stray)} sets not in track run "
                f"{t_run.run_id}: pass matching --tracks-run/--sets-run"
            )
    tables = build_all(tracks, sets, *_load_lookups())
    print(f"track run={t_run.run_id}, sets run={s_run.run_id if s_run else None}")
    print(summary(tables))
    if args.dry_run:
        return 0
    inputs = [t_run.path / silver.MANIFEST_FILE] + (
        [s_run.path / silver.MANIFEST_FILE] if s_run else []
    )
    for name, (run, written) in write_all(tables, inputs).items():
        print(f"{name}: run={run.run_id} ({'written' if written else 'unchanged, reused'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
