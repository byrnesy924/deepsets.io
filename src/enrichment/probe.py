"""Step 0 probe: which fields do Discogs, Spotify, Deezer and MusicBrainz return today?

Run: ``uv run python -m src.enrichment.probe`` (reads SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET /
DISCOGS_USER_TOKEN from .env). Prints field presence and rate-limit headers only: never response
bodies, tokens or secrets. About 40 requests in total, paced well under every API's limit.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable

import requests
from dotenv import load_dotenv

from src.utils.data_loading import PATHS

USER_AGENT = "BoilerRoomAnalytics-enrichment-probe/0.1 (hobby research project)"
TIMEOUT = 15

# Well-known electronic tracks spanning originals, remixes and older releases.
PROBE_TRACKS = [
    ("Caribou", "Sun"),
    ("Fred again..", "Marea (We've Lost Dancing)"),
    ("Four Tet", "Baby"),
    ("DJ Rashad", "Let It Go"),
    ("Floating Points", "Silhouettes (I, II & III)"),
    ("Daft Punk", "Around The World"),
    ("Burial", "Archangel"),
    ("Peggy Gou", "Starry Night"),
]


def _get(url: str, *, pause: float, **kwargs) -> requests.Response:
    time.sleep(pause)
    headers = {"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}
    return requests.get(url, headers=headers, timeout=TIMEOUT, **kwargs)


def _rate_headers(resp: requests.Response) -> dict[str, str]:
    return {k: v for k, v in resp.headers.items() if "ratelimit" in k.lower() or k == "Retry-After"}


def _has(obj: dict, path: str) -> str:
    """'yes' / 'empty' / 'missing' for a dotted path, e.g. 'album.label'."""
    node = obj
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return "missing"
        node = node[part]
    return "yes" if node not in (None, "", [], {}) else "empty"


def _report(name: str, rows: list[dict[str, str]]) -> None:
    print(f"\n=== {name} ===")
    for row in rows:
        print("  " + " | ".join(f"{k}={v}" for k, v in row.items()))


# --- Discogs --------------------------------------------------------------------------------


def probe_discogs() -> None:
    token = os.getenv("DISCOGS_USER_TOKEN")
    if not token:
        print("\n=== Discogs === skipped: DISCOGS_USER_TOKEN not set")
        return
    headers = {"Authorization": f"Discogs token={token}"}
    base = "https://api.discogs.com"
    rows, last_headers = [], {}
    for artist, track in PROBE_TRACKS:
        # `track` searches tracklist titles; legacy code put the title in `q`.
        resp = _get(
            f"{base}/database/search",
            pause=1.1,
            headers=headers,
            params={"artist": artist, "track": track, "type": "release", "per_page": 10},
        )
        last_headers = _rate_headers(resp)
        row = {"track": f"{artist} - {track}", "status": str(resp.status_code)}
        if resp.ok:
            results = resp.json().get("results", [])
            row["hits"] = str(len(results))
            if results:
                top = results[0]
                for field in ("genre", "style", "year", "label", "catno", "country", "format"):
                    row[field] = _has(top, field)
                rel = _get(f"{base}/releases/{top['id']}", pause=1.1, headers=headers)
                if rel.ok:
                    body = rel.json()
                    row["rel.tracklist"] = _has(body, "tracklist")
                    row["rel.styles"] = _has(body, "styles")
                    row["rel.community.have"] = _has(body, "community.have")
                    extra = any(t.get("extraartists") for t in body.get("tracklist", []))
                    row["rel.track_credits"] = "yes" if extra else "missing"
        rows.append(row)
    _report("Discogs", rows)
    print(f"  rate headers: {last_headers}")


# --- Spotify --------------------------------------------------------------------------------


def _spotify_token() -> str | None:
    cid, secret = os.getenv("SPOTIFY_CLIENT_ID"), os.getenv("SPOTIFY_CLIENT_SECRET")
    if not cid or not secret:
        return None
    resp = requests.post(
        "https://accounts.spotify.com/api/token",
        data={"grant_type": "client_credentials"},
        auth=(cid, secret),
        timeout=TIMEOUT,
    )
    if not resp.ok:
        print(f"\n=== Spotify === token request failed: HTTP {resp.status_code}")
        return None
    return resp.json()["access_token"]


def probe_spotify() -> None:
    token = _spotify_token()
    if token is None:
        print("\n=== Spotify === skipped (no credentials or token failed)")
        return
    headers = {"Authorization": f"Bearer {token}"}
    base = "https://api.spotify.com/v1"
    rows, artist_ids, track_ids = [], [], []
    for artist, track in PROBE_TRACKS:
        resp = _get(
            f"{base}/search",
            pause=0.3,
            headers=headers,
            params={"q": f'track:"{track}" artist:"{artist}"', "type": "track", "limit": 5},
        )
        row = {"track": f"{artist} - {track}", "status": str(resp.status_code)}
        if resp.ok:
            items = resp.json().get("tracks", {}).get("items", [])
            row["hits"] = str(len(items))
            if items:
                top = items[0]
                fields = ("external_ids.isrc", "popularity", "album.release_date", "duration_ms")
                for field in fields:
                    row[field] = _has(top, field)
                artist_ids.extend(a["id"] for a in top.get("artists", [])[:1])
                track_ids.append(top["id"])
        else:
            row["reason"] = resp.text[:120]
        rows.append(row)

    if artist_ids:
        single = _get(f"{base}/artists/{artist_ids[0]}", pause=0.3, headers=headers)
        row = {"endpoint": "GET /artists/{id}", "status": str(single.status_code)}
        if single.ok:
            body = single.json()
            row |= {f: _has(body, f) for f in ("genres", "popularity", "followers")}
        rows.append(row)
        bulk = _get(
            f"{base}/artists", pause=0.3, headers=headers, params={"ids": ",".join(artist_ids[:50])}
        )
        rows.append({"endpoint": "GET /artists?ids= (bulk)", "status": str(bulk.status_code)})
        if bulk.ok:
            # Genre strings are public catalogue metadata: printed to judge their usefulness.
            for artist in bulk.json().get("artists", []):
                if not artist:
                    rows.append({"artist": "(unknown id)", "genres": "null"})
                    continue
                genres = artist.get("genres") or []
                rows.append(
                    {
                        "artist": artist.get("name", "?"),
                        "n_genres": str(len(genres)),
                        "genres": ", ".join(genres[:5]) or "-",
                    }
                )
        feats = _get(f"{base}/audio-features/{track_ids[0]}", pause=0.3, headers=headers)
        rows.append({"endpoint": "GET /audio-features/{id}", "status": str(feats.status_code)})
    _report("Spotify (client credentials)", rows)


# --- Deezer ---------------------------------------------------------------------------------


def probe_deezer() -> None:
    base = "https://api.deezer.com"
    rows = []
    for artist, track in PROBE_TRACKS:
        resp = _get(f"{base}/search", pause=0.3, params={"q": f'artist:"{artist}" track:"{track}"'})
        row = {"track": f"{artist} - {track}", "status": str(resp.status_code)}
        data = resp.json().get("data", []) if resp.ok else []
        row["hits"] = str(len(data))
        if data:
            detail = _get(f"{base}/track/{data[0]['id']}", pause=0.3).json()
            for field in ("isrc", "bpm", "release_date", "contributors"):
                row[field] = _has(detail, field)
            row["bpm_nonzero"] = "yes" if detail.get("bpm") else "no"
            album = _get(f"{base}/album/{detail['album']['id']}", pause=0.3).json()
            row["album.genres"] = _has(album, "genres.data")
            row["album.label"] = _has(album, "label")
        rows.append(row)
    _report("Deezer", rows)


# --- MusicBrainz ----------------------------------------------------------------------------


def probe_musicbrainz() -> None:
    base = "https://musicbrainz.org/ws/2"
    rows = []
    for artist, track in PROBE_TRACKS[:4]:
        resp = _get(
            f"{base}/recording",
            pause=1.1,
            params={
                "query": f'recording:"{track}" AND artist:"{artist}"',
                "fmt": "json",
                "limit": 5,
            },
        )
        row = {"track": f"{artist} - {track}", "status": str(resp.status_code)}
        recs = resp.json().get("recordings", []) if resp.ok else []
        row["hits"] = str(len(recs))
        if recs:
            rec = _get(
                f"{base}/recording/{recs[0]['id']}",
                pause=1.1,
                params={"inc": "isrcs+tags+genres+releases", "fmt": "json"},
            ).json()
            for field in ("isrcs", "tags", "genres", "releases"):
                row[field] = _has(rec, field)
        rows.append(row)
    _report("MusicBrainz", rows)


def main(argv: list[str] | None = None) -> int:
    """Run every probe, or only those named: ``python -m src.enrichment.probe spotify``."""
    load_dotenv(PATHS.env_file)
    probes: dict[str, Callable[[], None]] = {
        "discogs": probe_discogs,
        "spotify": probe_spotify,
        "deezer": probe_deezer,
        "musicbrainz": probe_musicbrainz,
    }
    names = [n.lower() for n in (sys.argv[1:] if argv is None else argv)] or list(probes)
    unknown = [n for n in names if n not in probes]
    if unknown:
        print(f"unknown probe(s): {', '.join(unknown)}; choose from {', '.join(probes)}")
        return 2
    for probe in (probes[n] for n in names):
        try:
            probe()
        except requests.RequestException as e:
            print(f"\n=== {probe.__name__} === request error: {type(e).__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
