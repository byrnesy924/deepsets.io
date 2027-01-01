"""Discogs genres and styles for every track in silver (docs/enrichment_design.md, phase 2).

    uv run python -m src.enrichment.discogs --limit 200     # a small first run
    uv run python -m src.enrichment.discogs                 # everything due
    uv run python -m src.enrichment.discogs --dry-run       # count what is due, no requests

Discogs tags releases, so a track gets the ``genre`` and ``style`` lists of a release it is on.
One search per unique track (``Artist - TrackName`` in silver): ``/database/search`` with
``artist`` (the first credited artist) and ``track`` (Discogs matches it against tracklists),
``type=release``. A result counts when the release's artist (the part of its title before
`` - ``) is one of the track's credited artists; then a shared credit that includes one
(``release_artist_partial``); then a compilation (``compilation``); see ``match_result``. With
no match, a title with a bracketed version is searched once more without it. The search
result already carries ``genre``, ``style`` and ``year``, so no release is fetched.

Who is looked up, in order: tracks never looked up (most played first), unmatched answers older
than RETRY_DAYS, matched answers older than REFRESH_DAYS (each ± a fixed offset per track).
Discogs allows 60 authenticated requests a minute: requests are paced at ~1 per second.

Bronze (``src/enrichment/bronze.py``): ``data/raw/bronze/api/source=discogs/run=<runId>/``.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pandas as pd
import requests
from dotenv import load_dotenv

from src.enrichment.bronze import read_parts, write_manifest, write_part
from src.enrichment.matching import artists_match, spread_days
from src.silver import get_silver_run, latest_silver_run, make_run_id
from src.storage import LocalStorage, Storage
from src.utils.data_loading import PATHS

logger = logging.getLogger(__name__)

SOURCE = "discogs"
API = "https://api.discogs.com"
USER_AGENT = "BoilerRoomAnalytics-enrichment/0.1 (hobby research project)"
PREFIX = f"bronze/api/source={SOURCE}"

PAUSE_SECONDS = 1.05  # 60 requests/minute when authenticated
TIMEOUT = 20
MAX_ATTEMPTS = 4
RATE_LIMIT_WAIT = 61  # Discogs' window is a moving minute; it rarely sends Retry-After
PER_PAGE = 10
PART_SIZE = 100  # ~2 minutes of requests
REFRESH_DAYS = 365
RETRY_DAYS = 60
SPREAD = 1 / 6  # 365 ± 61 days, 60 ± 10 days

NEW, RETRY, REFRESH = "new", "retry", "refresh"
_CREDIT_SPLIT = re.compile(r"\s+(?:&|and|x|vs\.?|feat\.?|ft\.?|,|/)\s+|,\s*", re.IGNORECASE)
_ARTIST_COLS = re.compile(r"^(Artist|RemixOrEdit)\d+$")


# --- HTTP -----------------------------------------------------------------------------------


class DiscogsThrottled(RuntimeError):
    """Discogs kept answering 429: stop the run, keep what was done."""


@dataclass
class DiscogsClient:
    """Token-authenticated GETs, paced, retried, and recorded for bronze (``responses``)."""

    token: str
    session: requests.Session = field(default_factory=requests.Session)
    pause: float = PAUSE_SECONDS
    sleep: Callable[[float], None] = time.sleep
    responses: list[dict] = field(default_factory=list)
    requests_made: int = 0
    _last: float = 0.0

    def _wait(self) -> None:
        gap = self.pause - (time.monotonic() - self._last)
        if gap > 0:
            self.sleep(gap)
        self._last = time.monotonic()

    def get(self, path: str, params: dict) -> dict | None:
        """The JSON body, or None for a 4xx other than 429."""
        throttled = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._wait()
            self.requests_made += 1
            try:
                resp = self.session.get(
                    f"{API}{path}",
                    params=params,
                    headers={
                        "Authorization": f"Discogs token={self.token}",
                        "User-Agent": USER_AGENT,
                    },
                    timeout=TIMEOUT,
                )
            except requests.RequestException as e:
                logger.warning("discogs %s attempt %d: %s", path, attempt, type(e).__name__)
                self.sleep(2**attempt)
                continue
            self._record(path, params, resp)
            if resp.status_code == 429:
                throttled += 1
                self.sleep(int(resp.headers.get("Retry-After", RATE_LIMIT_WAIT)))
                continue
            if resp.status_code >= 500:
                self.sleep(2**attempt)
                continue
            if resp.headers.get("X-Discogs-Ratelimit-Remaining") == "0":
                self.sleep(RATE_LIMIT_WAIT)
            return resp.json() if resp.ok else None
        if throttled:
            raise DiscogsThrottled(f"{throttled} answers of 429 for {path}")
        raise requests.HTTPError(f"discogs {path}: gave up after {MAX_ATTEMPTS} attempts")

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
class TrackLookup:
    track_key: str  # silver "Artist - TrackName"
    artist: str  # silver Artist (the full credit)
    track: str
    status: str  # matched | no_match
    match_method: str | None = None  # release_artist | release_artist_partial | compilation
    discogs_release_id: int | None = None
    discogs_title: str | None = None
    year: int | None = None
    genres: list[str] = field(default_factory=list)
    styles: list[str] = field(default_factory=list)
    searched_title: str | None = None  # the title searched with (the bare title on a retry)
    fetched_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


@dataclass(frozen=True)
class Track:
    key: str
    artist: str
    track: str
    credited: tuple[str, ...]  # Artist0..n and RemixOrEdit0..n
    plays: int


def release_artists(title: str) -> tuple[str, list[str]]:
    """The release's artist credit (``"A & B - Album"`` -> ``"A & B"``) and its names."""
    credit = title.split(" - ", 1)[0].strip() if " - " in title else ""
    names = [n.strip() for n in _CREDIT_SPLIT.split(credit) if n and n.strip()]
    return credit, names


def _is_various(credit: str) -> bool:
    return credit.strip().lower() in {"various", "various artists"}


def _clean(tags: Iterable[str] | None) -> list[str]:
    return list(dict.fromkeys(t.strip().lower() for t in tags or [] if t and t.strip()))


def _year(value) -> int | None:
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


def match_result(t: Track, results: list[dict]) -> tuple[dict, str] | None:
    """The best result, with the method used, in this order (first result wins a tie):

    - ``release_artist``: the release's whole credit is the track's artist or one of its
      credited artists ("Chase & Status - Baddadan" for "Chase & Status & Hedex");
    - ``release_artist_partial``: one name in a shared credit is ("Banderas / Crystal Waters",
      a split release: its tags may describe the other artist);
    - ``compilation``: a "Various" release (Discogs' ``track`` filter says it holds the track).
    """
    best: tuple[int, dict] | None = None
    for r in results:
        credit, names = release_artists(r.get("title", ""))
        people = (t.artist, *t.credited)
        if any(artists_match(c, credit) for c in people):
            return r, "release_artist"
        if best is None or best[0] < 2:
            if any(artists_match(c, n) for c in people for n in names):
                best = (2, r)
            elif best is None and _is_various(credit):
                best = (1, r)
    if best is None:
        return None
    return best[1], "release_artist_partial" if best[0] == 2 else "compilation"


_VERSION = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")


def bare_title(title: str) -> str:
    """The title without bracketed versions: "Fable (Director's Cut Signature Mix)" -> "Fable"."""
    return _VERSION.sub("", title).strip()


def _search(client: DiscogsClient, t: Track, title: str) -> tuple[dict, str] | None:
    body = client.get(
        "/database/search",
        {"artist": t.credited[0], "track": title, "type": "release", "per_page": PER_PAGE},
    )
    return match_result(t, (body or {}).get("results") or [])


def lookup_track(client: DiscogsClient, t: Track) -> TrackLookup:
    """Search with the title as silver has it; if nothing matches and the title has a bracketed
    version, search once more with the bare title (``searched_title`` records which)."""
    searched = t.track
    hit = _search(client, t, searched)
    bare = bare_title(t.track)
    if hit is None and bare and bare != t.track:
        searched, hit = bare, _search(client, t, bare)
    if hit is None:
        return TrackLookup(t.key, t.artist, t.track, "no_match", searched_title=searched)
    r, method = hit
    return TrackLookup(
        t.key,
        t.artist,
        t.track,
        "matched",
        method,
        r.get("id"),
        r.get("title"),
        _year(r.get("year")),
        _clean(r.get("genre")),
        _clean(r.get("style")),
        searched_title=searched,
    )


# --- Candidates and the current view --------------------------------------------------------


def track_key(artist: str, track: str) -> str:
    return f"{artist} - {track}"


def candidates(df: pd.DataFrame) -> dict[str, Track]:
    """Every unique track in silver with a title and a credited artist, most played first."""

    def order(c: str) -> tuple[str, int]:
        return re.sub(r"\d+$", "", c), int(re.sub(r"\D", "", c))

    cols = sorted((c for c in df.columns if _ARTIST_COLS.match(c)), key=order)
    artist_cols = [c for c in cols if c.startswith("Artist")]
    remix_cols = [c for c in cols if c.startswith("RemixOrEdit")]
    rows = df.dropna(subset=["Artist", "TrackName"])[["Artist", "TrackName", *cols]]
    plays: Counter = Counter()
    first: dict[str, tuple] = {}
    for rec in rows.to_dict("records"):
        artist, track = str(rec["Artist"]).strip(), str(rec["TrackName"]).strip()
        if not artist or not track:
            continue
        key = track_key(artist, track)
        plays[key] += 1
        if key not in first:
            credited = [
                str(rec[c]).strip()
                for c in artist_cols + remix_cols
                if pd.notna(rec[c]) and str(rec[c]).strip()
            ]
            first[key] = (artist, track, tuple(dict.fromkeys(credited)) or (artist,))
    return {
        k: Track(k, *first[k], plays=n)
        for k, n in sorted(plays.items(), key=lambda x: (-x[1], x[0]))
    }


def load_track_lookups(storage: Storage) -> pd.DataFrame:
    """The newest answer per track across every run and part (empty frame if none). Answers
    from before the matching rules in ``match_result`` / ``lookup_track`` (no
    ``searched_title``) are left out, so they are looked up again."""
    df = read_parts(storage, PREFIX, "tracks", TrackLookup, key="track_key")
    if df.empty:
        return df
    if "searched_title" not in df:
        return df.iloc[0:0]
    return df[df["searched_title"].notna()].reset_index(drop=True)


def plan_lookups(
    keys: Iterable[str], known: pd.DataFrame, now: datetime | None = None
) -> list[tuple[str, str]]:
    """``(track_key, kind)``: new (in the order given: most played first), then retries, then
    refreshes. Windows vary by a fixed offset per track (``spread_days``)."""
    now = now or datetime.now(UTC)
    last = {r.track_key: (r.status, r.fetched_at) for r in known.itertuples()}
    plan: dict[str, list[tuple[str, str]]] = {NEW: [], RETRY: [], REFRESH: []}
    for key in keys:
        if key not in last:
            plan[NEW].append((key, NEW))
            continue
        status, at = last[key]
        kind, window = (REFRESH, REFRESH_DAYS) if status == "matched" else (RETRY, RETRY_DAYS)
        age = (now - at.to_pydatetime()) / timedelta(days=1)
        if age > window + spread_days(key, window, SPREAD):
            plan[kind].append((key, kind))
    return plan[NEW] + plan[RETRY] + plan[REFRESH]


# --- Run ------------------------------------------------------------------------------------


def run(
    client: DiscogsClient,
    storage: Storage,
    cands: dict[str, Track],
    *,
    silver_run_id: str,
    limit: int | None = None,
    max_minutes: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    run_id: str | None = None,
) -> dict:
    """Look up every due track (up to ``limit``), writing a bronze part every PART_SIZE. With
    ``max_minutes``, no new part is started after that long."""
    run_id = run_id or make_run_id()
    todo = plan_lookups(cands, load_track_lookups(storage))
    todo = todo[:limit] if limit else todo
    counts: Counter = Counter()
    part, written, stopped = 0, 0, None
    deadline = clock() + max_minutes * 60 if max_minutes else None
    try:
        for start in range(0, len(todo), PART_SIZE):
            if deadline and clock() >= deadline:
                stopped = f"time budget of {max_minutes} min used; the rest is due next run"
                logger.info(stopped)
                break
            chunk = todo[start : start + PART_SIZE]
            batch = []
            try:
                for key, _ in chunk:
                    batch.append(lookup_track(client, cands[key]))
            finally:
                if batch:  # keep a throttled part's finished lookups
                    part += 1
                    write_part(storage, PREFIX, run_id, part, client.responses, batch, "tracks")
                    written += len(batch)
                    counts.update(kind for _, kind in chunk[: len(batch)])
                    counts.update(lk.match_method or lk.status for lk in batch)
                    counts.update("with_styles" for lk in batch if lk.styles)
            logger.info(
                "discogs part %d: %d tracks (%d of %d)", part, len(batch), written, len(todo)
            )
    except DiscogsThrottled as e:
        stopped = str(e)
        logger.warning("stopped: Discogs throttled (%s); %d tracks kept", e, written)
    except requests.RequestException as e:  # gave up on one request: keep the finished parts
        stopped = f"{type(e).__name__}: {e}"
        logger.warning("stopped: %s; %d tracks kept", stopped, written)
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
    write_manifest(storage, PREFIX, run_id, manifest)
    return manifest


def report(lookups: pd.DataFrame, top: int = 20) -> str:
    if lookups.empty:
        return "no Discogs lookups yet"
    matched = lookups[lookups["status"] == "matched"]
    styles = Counter(s for ss in matched["styles"] for s in ss)
    genres = Counter(g for gs in matched["genres"] for g in gs)
    return "\n".join(
        [
            f"tracks looked up: {len(lookups)}",
            f"by status: {lookups['status'].value_counts().to_dict()}",
            f"by method: {matched['match_method'].value_counts().to_dict()}",
            f"matched with styles: {int((matched['styles'].map(len) > 0).sum())} of {len(matched)}",
            "genres: " + ", ".join(f"{g} ({n})" for g, n in genres.most_common(10)),
            f"top {top} styles: " + ", ".join(f"{s} ({n})" for s, n in styles.most_common(top)),
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--silver-run", help="silver run id (default: latest)")
    parser.add_argument("--limit", type=int, help="look up at most this many tracks")
    parser.add_argument(
        "--max-minutes", type=float, help="start no new part after this long (CI time budget)"
    )
    parser.add_argument("--dry-run", action="store_true", help="count what is due; no requests")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    silver = get_silver_run(args.silver_run) if args.silver_run else latest_silver_run()
    if silver is None:
        raise SystemExit("no silver run: build one with uv run python -m src.main")
    cands = candidates(pd.read_parquet(silver.data_path))
    storage = LocalStorage(PATHS.raw.dir)
    todo = plan_lookups(cands, load_track_lookups(storage))
    kinds = Counter(kind for _, kind in todo)
    hours = len(todo) * PAUSE_SECONDS / 3600
    print(
        f"silver run={silver.run_id}: {len(cands)} tracks, {len(todo)} due: {kinds[NEW]} new, "
        f"{kinds[RETRY]} retries, {kinds[REFRESH]} refreshes (~{hours:.1f} h at 1 request/s)"
    )
    if args.dry_run:
        return 0

    load_dotenv(PATHS.env_file)
    token = os.getenv("DISCOGS_USER_TOKEN")
    if not token:
        raise SystemExit("DISCOGS_USER_TOKEN not set in .env")
    manifest = run(
        DiscogsClient(token),
        storage,
        cands,
        silver_run_id=silver.run_id,
        limit=args.limit,
        max_minutes=args.max_minutes,
    )
    print(json.dumps({k: manifest[k] for k in ("runId", "written", "requests", "stopped")}))
    print(report(load_track_lookups(storage)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
