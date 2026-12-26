"""Spotify artist genres for every artist, remixer and DJ in silver (docs/enrichment_design.md).

    uv run python -m src.enrichment.spotify --limit 200     # a small first run
    uv run python -m src.enrichment.spotify                 # everything not looked up yet
    uv run python -m src.enrichment.spotify --dry-run       # count candidates, no requests

Spotify tags artists, not tracks, so the unit is the artist. The artist ID is found through one
of their tracks (``track:"T" artist:"A"``), taking the ID of the artist in the result whose name
matches, then ``GET /artists?ids=`` gives ``genres``. Artists with no matching track (DJs,
mostly) fall back to an artist search, accepted only when exactly one result has the same name.

Bronze, written in parts of ``PART_SIZE`` artists so an interrupted run keeps what it did::

    data/raw/bronze/api/source=spotify/run=<runId>/part-0001-responses.jsonl.gz   every request
    data/raw/bronze/api/source=spotify/run=<runId>/part-0001-artists.parquet      the answers
    data/raw/bronze/api/source=spotify/run=<runId>/manifest.json                  written last

``load_artist_lookups`` is the current view (newest answer per artist across all runs), which
also decides who is skipped: matched within ``REFRESH_DAYS``, unmatched within ``RETRY_DAYS``.
Overrides in ``src/resources/spotify_artist_overrides.csv`` (``artist,spotify_artist_id``; an
empty ID means never match) win over search.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import logging
import os
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests
from dotenv import load_dotenv

from src.silver import get_silver_run, latest_silver_run, make_run_id
from src.storage import LocalStorage, Storage
from src.utils.data_loading import PATHS

logger = logging.getLogger(__name__)

SOURCE = "spotify"
API = "https://api.spotify.com/v1"
TOKEN_URL = "https://accounts.spotify.com/api/token"
USER_AGENT = "BoilerRoomAnalytics-enrichment/0.1 (hobby research project)"
PREFIX = f"bronze/api/source={SOURCE}"
OVERRIDES = PATHS.root / "src" / "resources" / "spotify_artist_overrides.csv"

PAUSE_SECONDS = 0.5  # ~2 requests/s, far under Spotify's rolling 30 s window
TIMEOUT = 15
MAX_ATTEMPTS = 4
MAX_RETRY_AFTER = 120  # longer waits mean the app is throttled: stop rather than sleep
SEARCH_LIMIT = 10
TRACKS_PER_ARTIST = 3
ARTIST_BATCH = 50
PART_SIZE = 200
REFRESH_DAYS = 90
RETRY_DAYS = 30

NAME_COLUMNS = re.compile(r"^(Artist|DJ|RemixOrEdit)\d+$")


# --- Matching -------------------------------------------------------------------------------


def _fold(text: str) -> str:
    """Lower case, accents removed, ``&`` read as ``and``, punctuation to spaces."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"\s*&\s*", " and ", text)
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def artist_keys(name: str) -> set[str]:
    """Forms of an artist name that count as the same artist: as folded, without a leading
    "the", and without a trailing disambiguation such as "(NL)" or "(UK)"."""
    base = name.strip()
    forms = {base, re.sub(r"\s*\([^)]*\)\s*$", "", base)}
    keys = {_fold(f) for f in forms if f}
    keys |= {k[4:] for k in keys if k.startswith("the ")}
    return {k for k in keys if k}


def artists_match(a: str, b: str) -> bool:
    return bool(artist_keys(a) & artist_keys(b))


_VERSION_TAIL = re.compile(r"\s+-\s+.*$")  # Spotify's "Title - Extended Mix" / "- Remastered"
_BRACKETS = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_FEAT = re.compile(r"\b(feat|ft|featuring)\b.*$")


def title_key(title: str) -> str:
    """A title without versions, bracketed parts and featured artists."""
    text = _VERSION_TAIL.sub("", title.strip())
    text = _BRACKETS.sub(" ", text)
    return _FEAT.sub("", _fold(text)).strip()


def titles_match(a: str, b: str) -> bool:
    ka, kb = title_key(a), title_key(b)
    return bool(ka) and ka == kb


# --- HTTP -----------------------------------------------------------------------------------


class SpotifyThrottled(RuntimeError):
    """Spotify asked to wait longer than MAX_RETRY_AFTER: stop the run, keep what was done."""


@dataclass
class SpotifyClient:
    """Client-credentials GETs, paced, retried, and recorded for bronze (``responses``)."""

    client_id: str
    client_secret: str
    session: requests.Session = field(default_factory=requests.Session)
    pause: float = PAUSE_SECONDS
    sleep: Callable[[float], None] = time.sleep
    responses: list[dict] = field(default_factory=list)
    requests_made: int = 0
    _token: str | None = None
    _token_expires: float = 0.0
    _last: float = 0.0

    def _refresh_token(self) -> None:
        resp = self.session.post(
            TOKEN_URL,
            data={"grant_type": "client_credentials"},
            auth=(self.client_id, self.client_secret),
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        body = resp.json()
        self._token = body["access_token"]
        self._token_expires = time.monotonic() + int(body.get("expires_in", 3600)) - 60

    def _wait(self) -> None:
        gap = self.pause - (time.monotonic() - self._last)
        if gap > 0:
            self.sleep(gap)
        self._last = time.monotonic()

    def get(self, path: str, params: dict) -> dict | None:
        """The JSON body, or None for a 4xx other than 401/429 (bad query, unknown id)."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if self._token is None or time.monotonic() >= self._token_expires:
                self._refresh_token()
            self._wait()
            self.requests_made += 1
            try:
                resp = self.session.get(
                    f"{API}{path}",
                    params=params,
                    headers={"Authorization": f"Bearer {self._token}", "User-Agent": USER_AGENT},
                    timeout=TIMEOUT,
                )
            except requests.RequestException as e:
                logger.warning("spotify %s attempt %d: %s", path, attempt, type(e).__name__)
                self.sleep(2**attempt)
                continue
            self._record(path, params, resp)
            if resp.status_code == 401:
                self._token = None
                continue
            if resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", "5"))
                if wait > MAX_RETRY_AFTER:
                    raise SpotifyThrottled(f"Retry-After {wait}s")
                self.sleep(wait + 1)
                continue
            if resp.status_code >= 500:
                self.sleep(2**attempt)
                continue
            if resp.ok:
                return resp.json()
            logger.info("spotify %s %s -> %d", path, params, resp.status_code)
            return None
        raise requests.HTTPError(f"spotify {path}: gave up after {MAX_ATTEMPTS} attempts")

    def _record(self, path: str, params: dict, resp: requests.Response) -> None:
        try:
            body = resp.json()
        except ValueError:
            body = None
        self.responses.append(
            {
                "fetched_at": datetime.now(UTC).isoformat(),
                "endpoint": path,
                "params": params,
                "status": resp.status_code,
                "body": body,
            }
        )


# --- Lookup ---------------------------------------------------------------------------------


@dataclass
class ArtistLookup:
    artist: str
    status: str  # matched | no_match | ambiguous | override_none
    match_method: str | None = None  # track_search | name_search | override
    spotify_artist_id: str | None = None
    spotify_name: str | None = None
    matched_track: str | None = None
    genres: list[str] = field(default_factory=list)
    popularity: int | None = None
    followers: int | None = None
    fetched_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


def _search_by_track(client: SpotifyClient, artist: str, track: str) -> tuple[str, str] | None:
    body = client.get(
        "/search",
        {"q": f'track:"{track}" artist:"{artist}"', "type": "track", "limit": SEARCH_LIMIT},
    )
    for item in ((body or {}).get("tracks") or {}).get("items") or []:
        if not item or not titles_match(track, item.get("name", "")):
            continue
        for a in item.get("artists") or []:
            if a.get("id") and artists_match(artist, a.get("name", "")):
                return a["id"], a["name"]
    return None


def _search_by_name(client: SpotifyClient, artist: str) -> tuple[str, list[tuple[str, str]]]:
    body = client.get("/search", {"q": f'artist:"{artist}"', "type": "artist", "limit": 10})
    items = ((body or {}).get("artists") or {}).get("items") or []
    exact = [(a["id"], a["name"]) for a in items if a and artists_match(artist, a.get("name", ""))]
    return ("matched" if len(exact) == 1 else "ambiguous" if exact else "no_match"), exact


def name_search_ok(artist: str) -> bool:
    """Whether a name is distinctive enough to match on the name alone: no "?" (characters the
    source lost, so "?????GLITTER??" would match any "Glitter"), at least 4 letters or digits,
    and not only digits ("206", "4x4" and the like name many artists)."""
    compact = re.sub(r"\W", "", _fold(artist))
    return "?" not in artist and len(compact) >= 4 and not compact.isdigit()


def resolve_artist(client: SpotifyClient, artist: str, tracks: Iterable[str]) -> ArtistLookup:
    """Find the artist's Spotify ID: through their tracks first, then by name (only for names
    that pass ``name_search_ok``)."""
    for track in tracks:
        hit = _search_by_track(client, artist, track)
        if hit:
            return ArtistLookup(artist, "matched", "track_search", *hit, matched_track=track)
    if not name_search_ok(artist):
        return ArtistLookup(artist, "no_match")
    status, exact = _search_by_name(client, artist)
    if status == "matched":
        return ArtistLookup(artist, status, "name_search", *exact[0])
    return ArtistLookup(artist, status)


def fill_artist_details(client: SpotifyClient, lookups: list[ArtistLookup]) -> set[str]:
    """Genres, popularity and followers for every matched lookup, 50 IDs per request. Returns
    the IDs Spotify answered for (an ID it no longer knows is left out)."""
    ids = list(dict.fromkeys(lk.spotify_artist_id for lk in lookups if lk.spotify_artist_id))
    details: dict[str, dict] = {}
    for start in range(0, len(ids), ARTIST_BATCH):
        batch = ids[start : start + ARTIST_BATCH]
        body = client.get("/artists", {"ids": ",".join(batch)})
        for a in (body or {}).get("artists") or []:
            if a:
                details[a["id"]] = a
    for lk in lookups:
        a = details.get(lk.spotify_artist_id or "")
        if a:
            lk.spotify_name = a.get("name", lk.spotify_name)
            lk.genres = [g.strip().lower() for g in a.get("genres") or [] if g.strip()]
            lk.popularity = a.get("popularity")
            lk.followers = (a.get("followers") or {}).get("total")
    return set(details)


# --- Candidates, overrides and the current view ---------------------------------------------


def candidates(df: pd.DataFrame, per_artist: int = TRACKS_PER_ARTIST) -> dict[str, list[str]]:
    """Every name in the split name columns, with up to ``per_artist`` of their tracks (most
    played first) to search with. A DJ or remixer with no track credit gets an empty list."""
    cols = [c for c in df.columns if NAME_COLUMNS.match(c)]
    artist_cols = [c for c in cols if c.startswith(("Artist", "RemixOrEdit"))]
    plays: dict[str, Counter] = {}
    for col in artist_cols:
        rows = df[[col, "TrackName"]].dropna()
        for name, track in rows.itertuples(index=False):
            plays.setdefault(str(name).strip(), Counter())[str(track).strip()] += 1
    names = {str(n).strip() for c in cols for n in df[c].dropna().unique()} - {""}
    return {
        n: [t for t, _ in plays.get(n, Counter()).most_common(per_artist)] for n in sorted(names)
    }


def load_overrides(path: Path = OVERRIDES) -> dict[str, str | None]:
    if not path.is_file():
        return {}
    df = pd.read_csv(path, dtype=str, keep_default_na=False, comment="#")
    return {r.artist.strip(): (r.spotify_artist_id.strip() or None) for r in df.itertuples()}


def _part_keys(storage: Storage) -> list[str]:
    return [k for k in storage.list(f"{PREFIX}/") if k.endswith("-artists.parquet")]


def load_artist_lookups(storage: Storage) -> pd.DataFrame:
    """The newest answer per artist across every run and part (empty frame if none). Name-only
    matches that ``name_search_ok`` now rejects are left out, so they are looked up again."""
    frames = [pd.read_parquet(io.BytesIO(storage.get(k) or b"")) for k in _part_keys(storage)]
    if not frames:
        return pd.DataFrame(columns=[f.name for f in ArtistLookup.__dataclass_fields__.values()])
    df = pd.concat(frames, ignore_index=True)
    df["fetched_at"] = pd.to_datetime(df["fetched_at"], utc=True, format="ISO8601")
    df = df.sort_values("fetched_at").drop_duplicates("artist", keep="last")
    stale_rule = (df["match_method"] == "name_search") & ~df["artist"].map(name_search_ok)
    return df[~stale_rule].reset_index(drop=True)


NEW, RETRY, REFRESH = "new", "retry", "refresh"  # also the order they are worked through
SPREAD = 1 / 6  # windows vary by up to ±1/6 per artist: 90 ± 15 days, 30 ± 5 days


def _spread_days(name: str, window: int) -> float:
    """A fixed offset per artist (from a hash of the name, so it is the same on every run), so
    answers fetched on the same day do not all go stale on the same day."""
    unit = int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:4], "big") / 2**32
    return (unit * 2 - 1) * window * SPREAD


@dataclass(frozen=True)
class Due:
    name: str
    kind: str  # NEW | RETRY | REFRESH
    previous: object | None = None  # the last answer (a row of ``load_artist_lookups``)


def plan_lookups(
    names: Iterable[str], known: pd.DataFrame, now: datetime | None = None
) -> list[Due]:
    """Who to look up, in order: names never looked up, then unmatched answers older than
    RETRY_DAYS, then matched answers older than REFRESH_DAYS (each window ± its spread). A
    refresh reuses the saved Spotify ID; only new names and retries are searched."""
    now = now or datetime.now(UTC)
    last = {r.artist: r for r in known.itertuples()}
    plan: dict[str, list[Due]] = {NEW: [], RETRY: [], REFRESH: []}
    for name in names:
        prev = last.get(name)
        if prev is None:
            plan[NEW].append(Due(name, NEW))
            continue
        matched = prev.status == "matched"
        window = REFRESH_DAYS if matched else RETRY_DAYS
        age = (now - prev.fetched_at.to_pydatetime()) / timedelta(days=1)
        if age > window + _spread_days(name, window):
            kind = REFRESH if matched and prev.spotify_artist_id else RETRY
            plan[kind].append(Due(name, kind, prev))
    return plan[NEW] + plan[RETRY] + plan[REFRESH]


def due(names: Iterable[str], known: pd.DataFrame, now: datetime | None = None) -> list[str]:
    """The names ``plan_lookups`` would look up, in its order."""
    return [d.name for d in plan_lookups(names, known, now)]


# --- Run ------------------------------------------------------------------------------------


def _write_part(storage: Storage, run_id: str, part: int, client: SpotifyClient, rows) -> None:
    base = f"{PREFIX}/run={run_id}/part-{part:04d}"
    lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in client.responses)
    storage.put(
        f"{base}-responses.jsonl.gz",
        gzip.compress(lines.encode("utf-8")),
        content_type="application/gzip",
    )
    buf = io.BytesIO()
    pd.DataFrame([asdict(r) for r in rows]).to_parquet(buf, index=False)
    storage.put(f"{base}-artists.parquet", buf.getvalue(), content_type="application/parquet")
    client.responses.clear()


def _first_answer(
    client: SpotifyClient, d: Due, cands: dict[str, list[str]], overrides: dict[str, str | None]
) -> ArtistLookup:
    """An override, a refresh of the saved ID (no search), or a search."""
    if d.name in overrides:
        oid = overrides[d.name]
        status = "matched" if oid else "override_none"
        return ArtistLookup(d.name, status, "override", spotify_artist_id=oid)
    if d.kind == REFRESH:
        prev = d.previous
        return ArtistLookup(
            d.name,
            "matched",
            prev.match_method,
            prev.spotify_artist_id,
            prev.spotify_name,
            matched_track=prev.matched_track,
        )
    return resolve_artist(client, d.name, cands[d.name])


def run(
    client: SpotifyClient,
    storage: Storage,
    cands: dict[str, list[str]],
    *,
    silver_run_id: str,
    limit: int | None = None,
    max_minutes: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    overrides: dict[str, str | None] | None = None,
    run_id: str | None = None,
) -> dict:
    """Look up every due candidate (up to ``limit``; order and rules in ``plan_lookups``),
    writing a bronze part every PART_SIZE.
    With ``max_minutes``, no new part is started after that long (a part takes ~3 minutes)."""
    run_id = run_id or make_run_id()
    overrides = overrides or {}
    todo = plan_lookups(cands, load_artist_lookups(storage))
    todo = todo[:limit] if limit else todo
    counts: Counter = Counter()
    part, written, stopped = 0, 0, None
    try:
        deadline = clock() + max_minutes * 60 if max_minutes else None
        for start in range(0, len(todo), PART_SIZE):
            if deadline and clock() >= deadline:
                stopped = f"time budget of {max_minutes} min used; the rest is due next run"
                logger.info(stopped)
                break
            chunk = todo[start : start + PART_SIZE]
            batch = [_first_answer(client, d, cands, overrides) for d in chunk]
            known_ids = fill_artist_details(client, batch)
            # A refreshed ID Spotify no longer knows (artist removed or merged): search again.
            for i, (d, lk) in enumerate(zip(chunk, batch, strict=True)):
                if d.kind == REFRESH and lk.match_method != "override":
                    if lk.spotify_artist_id not in known_ids:
                        batch[i] = resolve_artist(client, d.name, cands[d.name])
                        fill_artist_details(client, [batch[i]])
            counts.update(d.kind for d in chunk)
            part += 1
            _write_part(storage, run_id, part, client, batch)
            written += len(batch)
            counts.update(lk.match_method or lk.status for lk in batch)
            counts.update("with_genres" for lk in batch if lk.genres)
            logger.info(
                "spotify part %d: %d artists (%d of %d)", part, len(batch), written, len(todo)
            )
    except SpotifyThrottled as e:
        stopped = str(e)
        logger.warning("stopped: Spotify throttled (%s); %d artists kept", e, written)
    manifest = {
        "source": SOURCE,
        "runId": run_id,
        "silverRunId": silver_run_id,
        "candidates": len(cands),
        "due": len(todo),
        "written": written,
        "parts": part,
        "requests": client.requests_made,
        "counts": dict(counts),
        "stopped": stopped,
    }
    storage.put(
        f"{PREFIX}/run={run_id}/manifest.json",
        json.dumps(manifest, indent=2).encode("utf-8"),
        content_type="application/json",
    )
    return manifest


def report(lookups: pd.DataFrame, top: int = 20) -> str:
    if lookups.empty:
        return "no Spotify lookups yet"
    matched = lookups[lookups["status"] == "matched"]
    with_genres = matched[matched["genres"].map(len) > 0]
    tags = Counter(g for gs in with_genres["genres"] for g in gs)
    lines = [
        f"artists looked up: {len(lookups)}",
        f"by status: {lookups['status'].value_counts().to_dict()}",
        f"by method: {matched['match_method'].value_counts().to_dict()}",
        f"matched with genres: {len(with_genres)} of {len(matched)}",
        f"top {top} genres: " + ", ".join(f"{g} ({n})" for g, n in tags.most_common(top)),
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--silver-run", help="silver run id (default: latest)")
    parser.add_argument("--limit", type=int, help="look up at most this many artists")
    parser.add_argument(
        "--max-minutes", type=float, help="start no new part after this long (CI time budget)"
    )
    parser.add_argument("--dry-run", action="store_true", help="count candidates; no requests")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    silver = get_silver_run(args.silver_run) if args.silver_run else latest_silver_run()
    if silver is None:
        raise SystemExit("no silver run: build one with uv run python -m src.main")
    cands = candidates(pd.read_parquet(silver.data_path))
    storage = LocalStorage(PATHS.raw.dir)
    todo = plan_lookups(cands, load_artist_lookups(storage))
    kinds = Counter(d.kind for d in todo)
    print(
        f"silver run={silver.run_id}: {len(cands)} names, {len(todo)} due: "
        f"{kinds[NEW]} new, {kinds[RETRY]} retries, {kinds[REFRESH]} refreshes (ID only, "
        f"~{-(-kinds[REFRESH] // ARTIST_BATCH)} requests)"
    )
    if args.dry_run:
        return 0

    load_dotenv(PATHS.env_file)
    cid, secret = os.getenv("SPOTIFY_CLIENT_ID"), os.getenv("SPOTIFY_CLIENT_SECRET")
    if not cid or not secret:
        raise SystemExit("SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET not set in .env")
    manifest = run(
        SpotifyClient(cid, secret),
        storage,
        cands,
        silver_run_id=silver.run_id,
        limit=args.limit,
        max_minutes=args.max_minutes,
        overrides=load_overrides(),
    )
    print(json.dumps({k: manifest[k] for k in ("runId", "written", "requests", "stopped")}))
    print(report(load_artist_lookups(storage)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
