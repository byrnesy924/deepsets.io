"""YouTube Data API v3 client for video upload dates (``videos.list``).

- ``GET https://www.googleapis.com/youtube/v3/videos?part=snippet&id=<up to 50 ids>&key=<key>``
  costs 1 quota unit per call; the free quota is 10,000 units a day, so 50 ids a unit covers
  every set we hold many times over.
- The key comes from ``YOUTUBE_API_KEY`` locally (Secrets Manager on AWS). It is never logged
  and never written to the cache.
- Answers are cached in a JSON file (``data/processed/youtube_videos.json``) keyed by video id,
  so a re-run spends no quota on videos already looked up. A video the API doesn't return
  (deleted or private) is cached as ``null``.

This uses the API, not YouTube pages: YouTube's terms forbid scraping its site.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

API_URL = "https://www.googleapis.com/youtube/v3/videos"
BATCH = 50  # the API's maximum ids per call
ENV_KEY = "YOUTUBE_API_KEY"


class YouTubeApiError(RuntimeError):
    pass


@dataclass(frozen=True)
class VideoInfo:
    video_id: str
    published_at: datetime | None  # upload / publish time (UTC)
    title: str | None
    channel_title: str | None


def parse_videos(body: dict) -> dict[str, VideoInfo]:
    """``videos.list`` response -> info by video id. Pure."""
    out = {}
    for item in body.get("items") or []:
        snippet = item.get("snippet") or {}
        published = snippet.get("publishedAt")
        out[item["id"]] = VideoInfo(
            video_id=item["id"],
            published_at=datetime.fromisoformat(published.replace("Z", "+00:00"))
            if published
            else None,
            title=snippet.get("title"),
            channel_title=snippet.get("channelTitle"),
        )
    return out


def _to_json(info: VideoInfo | None) -> dict | None:
    if info is None:
        return None
    data = asdict(info)
    data["published_at"] = info.published_at.isoformat() if info.published_at else None
    return data


def _from_json(data: dict | None) -> VideoInfo | None:
    if data is None:
        return None
    published = data.get("published_at")
    return VideoInfo(
        video_id=data["video_id"],
        published_at=datetime.fromisoformat(published) if published else None,
        title=data.get("title"),
        channel_title=data.get("channel_title"),
    )


class YouTubeClient:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        cache_path: Path | None = None,
        session: requests.Session | None = None,
        min_delay: float = 1.0,
        timeout: float = 30.0,
        sleep=time.sleep,
    ):
        self.api_key = api_key or os.environ.get(ENV_KEY)
        self.cache_path = cache_path
        self.session = session or requests.Session()
        self.min_delay, self.timeout, self._sleep = min_delay, timeout, sleep
        self.calls = 0
        self._cache: dict[str, VideoInfo | None] = {}
        if cache_path is not None and cache_path.is_file():
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            self._cache = {vid: _from_json(v) for vid, v in raw.items()}

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def _save(self) -> None:
        if self.cache_path is None:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        data = {vid: _to_json(v) for vid, v in sorted(self._cache.items())}
        self.cache_path.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def videos(self, video_ids) -> dict[str, VideoInfo | None]:
        """Info for each id (``None`` when YouTube has no such public video). Cached ids cost
        nothing; without a key, only cached ids are answered."""
        wanted = sorted({v for v in video_ids if v})
        missing = [v for v in wanted if v not in self._cache]
        if missing and not self.enabled:
            logger.info("No %s set: %d videos not looked up", ENV_KEY, len(missing))
        elif missing:
            for start in range(0, len(missing), BATCH):
                batch = missing[start : start + BATCH]
                if self.calls:
                    self._sleep(self.min_delay)
                found = self._call(batch)
                self._cache.update({vid: found.get(vid) for vid in batch})
            self._save()
        return {v: self._cache[v] for v in wanted if v in self._cache}

    def _call(self, ids: list[str]) -> dict[str, VideoInfo]:
        self.calls += 1
        params = {"part": "snippet", "id": ",".join(ids), "key": self.api_key, "maxResults": BATCH}
        response = self.session.get(API_URL, params=params, timeout=self.timeout)
        if response.status_code != 200:
            # The message can echo request details; keep only the API's error reason.
            try:
                reason = response.json()["error"]["errors"][0]["reason"]
            except (ValueError, KeyError, IndexError, TypeError):
                reason = "unknown"
            raise YouTubeApiError(f"videos.list failed: HTTP {response.status_code} ({reason})")
        return parse_videos(response.json())
