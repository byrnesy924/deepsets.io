"""Date the sets of an undated site by matching them to dated 1001tracklists sets.

    uv run python -m src.set_dates --site brizm                      # every Brizm platform
    uv run python -m src.set_dates --site ryser --platform BoilerRoom HOR
    uv run python -m src.set_dates --site brizm --no-youtube         # never call the API

Reads the bronze current views (``data/raw/bronze/``) and the legacy 1001tracklists CSV; writes
``data/processed/set_dates/site=<site>/set_dates.parquet`` (one row per set: date, method,
confidence, matched reference) and ``summary.json`` next to it. Bronze is not changed.

The YouTube step runs when ``YOUTUBE_API_KEY`` is set (or with videos already in the cache,
``data/processed/youtube_videos.json``); without either, sets fall through to the DJ-only rule.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from src.scrapers.bronze_store import BronzeStore
from src.scrapers.sites import brizm, ryser
from src.set_dates import match, references
from src.set_dates.youtube import YouTubeClient
from src.storage import LocalStorage
from src.utils.data_loading import PATHS, load_raw_tracklists

logger = logging.getLogger(__name__)

SITES = {"brizm": brizm.PLATFORMS, "ryser": ryser.PLATFORMS}
REFERENCE_SITE = "1001tracklists"
LEGACY_PLATFORM = "BoilerRoom"  # the legacy CSV holds Boiler Room sets only


def _views(store: BronzeStore, site: str, platforms: list[str]) -> dict[str, dict]:
    views = {p: store.current_view(site, p) for p in platforms}
    return {p: v for p, v in views.items() if not v["sets"].empty}


def _video_ids(views: dict[str, dict]) -> list[str]:
    ids = set()
    for view in views.values():
        links = view["set_links"]
        ids.update(links.loc[links["link_type"] == "youtube", "media_id"].dropna())
    return sorted(ids)


def build_references(store: BronzeStore, platform: str, legacy: pd.DataFrame | None):
    refs = references.bronze_sets(store.current_view(REFERENCE_SITE, platform))
    if legacy is not None and platform == LEGACY_PLATFORM:
        refs = references.merge_references(refs, references.legacy_sets(legacy, platform))
    return [r for r in refs if r.set_date is not None]


def run(
    store: BronzeStore,
    site: str,
    platforms: list[str],
    *,
    legacy: pd.DataFrame | None,
    youtube: YouTubeClient | None,
) -> tuple[pd.DataFrame, dict]:
    views = _views(store, site, platforms)
    videos = youtube.videos(_video_ids(views)) if youtube else {}
    upload_dates = {vid: v.published_at.date() for vid, v in videos.items() if v and v.published_at}

    results, checks, seen = [], Counter(), set()
    for platform in sorted(views):
        view = views[platform]
        titles = _youtube_titles(view, videos)
        targets = references.bronze_sets(view, extra_text=titles)
        refs = build_references(store, platform, legacy)
        logger.info("%s/%s: %d sets, %d dated references", site, platform, len(targets), len(refs))
        for target in targets:
            if target.set_id in seen:  # a ryser set listed under two platforms
                continue
            seen.add(target.set_id)
            result = match.match_set(target, refs, upload_dates)
            results.append(result)
            if result.method == "video_id":  # does the fuzzy rule agree with the exact one?
                fuzzy = match.fuzzy_only(target, refs)
                if fuzzy is None or fuzzy.method == "dj_only":
                    checks["fuzzy_missed"] += 1
                elif fuzzy.ref.set_date == result.set_date:
                    checks["fuzzy_agreed"] += 1
                else:
                    checks["fuzzy_disagreed"] += 1

    df = pd.DataFrame([asdict(r) for r in results])
    summary = {
        "site": site,
        "sets": len(df),
        "byPlatformMethod": {p: dict(Counter(g["method"])) for p, g in df.groupby("platform")}
        if len(df)
        else {},
        "byMethod": dict(Counter(df["method"])) if len(df) else {},
        "dated": int(df["set_date"].notna().sum()) if len(df) else 0,
        "fuzzyCheckOnVideoIdMatches": dict(checks),
        "youtubeLookups": {
            "enabled": bool(youtube and youtube.enabled),
            "videos": len(_video_ids(views)),
            "answered": len(videos),
            "apiCalls": youtube.calls if youtube else 0,
        },
    }
    return df, summary


def _youtube_titles(view: dict, videos: dict) -> dict[str, list[str]]:
    links = view["set_links"]
    yt = links[links["link_type"] == "youtube"]
    out: dict[str, list[str]] = {}
    for set_id, vid in zip(yt["set_id"], yt["media_id"], strict=True):
        info = videos.get(vid)
        if info and info.title:
            out.setdefault(set_id, []).append(info.title)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--site", required=True, choices=sorted(SITES))
    parser.add_argument("--platform", nargs="*", default=[], help="default: every platform")
    parser.add_argument("--root", type=Path, default=PATHS.raw.dir, help="bronze root folder")
    parser.add_argument("--out", type=Path, default=PATHS.processed.dir / "set_dates")
    parser.add_argument("--no-legacy", action="store_true", help="skip the legacy 1001 CSV")
    parser.add_argument("--no-youtube", action="store_true", help="never call the YouTube API")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    platforms = args.platform or [p.platform for p in SITES[args.site]]
    store = BronzeStore(LocalStorage(args.root))
    legacy = None if args.no_legacy else load_raw_tracklists()
    youtube = (
        None
        if args.no_youtube
        else YouTubeClient(cache_path=PATHS.processed.dir / "youtube_videos.json")
    )
    df, summary = run(store, args.site, platforms, legacy=legacy, youtube=youtube)

    out = args.out / f"site={args.site}"
    out.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out / "set_dates.parquet", index=False)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Wrote {out / 'set_dates.parquet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
