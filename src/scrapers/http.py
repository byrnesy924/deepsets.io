"""One polite HTTP client for every scraper.

- Honest User-Agent, no browser imitation. No cookies, except an account's session cookie
  when the site has agreed to it (``cookie``, sent to ``cookie_host`` only; never logged).
- Only talks to ``allowed_hosts`` (required: no default, so a new scraper can't forget it). A URL
  on any other host is never requested, not even for its robots.txt, and neither is a redirect
  to one: a scraped page's link can't point the client somewhere else.
- Obeys robots.txt (fetched once per client): a disallowed URL is never requested. Rules are
  matched as RFC 9309 says (``Robots``), the same on every Python version.
- Waits ``min_delay`` + random jitter between requests (robots ``Crawl-delay`` if larger).
- ``limit_statuses``: the site's access-limit answers ("limited"), never retried; the caller
  stops its run at the first one. 1001tracklists uses ``LIMIT_STATUSES`` (401 / 206 / 429: it
  answers ~48 set pages, then 401/206 for hours; seen 2026-12-09).
- 429 (when not a limit status) / 5xx / other errors: backs off (30 s, 60 s, 120 s by
  default), then gives up and reports it.
- Five 403s in a row raise ``BlockedError``: the site is refusing us, so the run stops.

``sleep``, ``clock`` and the session are injectable, so tests run instantly and offline. On
AWS the state machine does the waiting instead (docs/web_scraper_design.md).
"""

from __future__ import annotations

import logging
import random
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import unquote, urljoin, urlsplit

import requests

logger = logging.getLogger(__name__)


class Robots:
    """robots.txt rules, matched as RFC 9309 says: the longest matching rule wins, ``Allow`` on
    a tie, ``*`` and a trailing ``$`` in paths. ``urllib.robotparser`` used the first matching
    rule until its 2025 patch releases (so ``Allow: /`` before ``Disallow: /user/`` allowed
    everything on an older Python, e.g. CI's 3.12.3); this gives one answer everywhere.

    Same ``can_fetch`` / ``crawl_delay`` methods as ``RobotFileParser``. Groups: the ones naming
    the agent's product token (``deepsets`` in ``deepsets/1.0 (+…)``), else ``*``."""

    def __init__(self, lines: list[str]):
        self._groups: list[tuple[set[str], list[tuple[bool, str]], float | None]] = []
        agents: set[str] | None = None
        for raw in lines:
            key, _, value = raw.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if agents is None or self._groups[-1][1] or self._groups[-1][2] is not None:
                    agents = set()
                    self._groups.append((agents, [], None))
                agents.add(value.lower())
            elif agents is None:
                continue  # rules before any User-agent line belong to no group
            elif key in ("allow", "disallow") and value:
                self._groups[-1][1].append((key == "allow", value))
            elif key == "crawl-delay":
                try:
                    self._groups[-1] = (*self._groups[-1][:2], float(value))
                except ValueError:
                    logger.warning("robots.txt: unreadable Crawl-delay %r", value)

    def _for(self, user_agent: str) -> list[tuple[set[str], list, float | None]]:
        token = user_agent.split("/", 1)[0].strip().lower()
        named = [g for g in self._groups if token in g[0]]
        return named or [g for g in self._groups if "*" in g[0]]

    @staticmethod
    def _length(pattern: str, target: str) -> int:
        """Length of ``pattern`` when it matches the start of ``target``, else -1."""
        anchored = pattern.endswith("$")
        body = re.escape(unquote(pattern[:-1] if anchored else pattern)).replace(r"\*", ".*")
        return len(pattern) if re.match(body + (r"\Z" if anchored else ""), target) else -1

    def can_fetch(self, user_agent: str, url: str) -> bool:
        parts = urlsplit(url)
        target = unquote(parts.path or "/") + (f"?{unquote(parts.query)}" if parts.query else "")
        if target == "/robots.txt":
            return True
        best, allow = -1, True
        for _, rules, _ in self._for(user_agent):
            for allows, pattern in rules:
                n = self._length(pattern, target)
                if n > best:
                    best, allow = n, allows
                elif n == best >= 0 and allows:
                    allow = True  # a tie goes to Allow
        return allow

    def crawl_delay(self, user_agent: str) -> float | None:
        delays = [g[2] for g in self._for(user_agent) if g[2] is not None]
        return max(delays) if delays else None


# 1001tracklists' "you've had enough" answers: 401 (log in to see more), 206 (a cut-short
# page, seen in the same refusal blocks) and 429 (too many requests).
LIMIT_STATUSES = frozenset({206, 401, 429})

USER_AGENT = "deepsets-boiler-room-scraper/1.0 (hobby research project; +https://map.deepsets.io)"


def _clean_cookie(value: str | None) -> str | None:
    """The ``Cookie`` header value as pasted: drop a BOM, whitespace and a "Cookie:" prefix."""
    if not value:
        return None
    value = value.lstrip("\ufeff").strip()
    if value.lower().startswith("cookie:"):
        value = value[len("cookie:") :].strip()
    return value or None


class BlockedError(RuntimeError):
    """Too many 403s in a row: stop the run rather than keep knocking."""


class OffHostError(Exception):
    """A redirect that would leave the client's allowed hosts. Raised from a response hook,
    before the next request is sent."""


def _host_of(url: str) -> str | None:
    """The lower-case host of a URL; None when it has none or is malformed (never raises)."""
    try:
        return urlsplit(url).hostname
    except ValueError:  # an unclosed IPv6 bracket, ...
        return None


def hosts_of(*urls: str) -> frozenset[str]:
    """The host names of some URLs: ``PoliteClient(allowed_hosts=hosts_of(BASE_URL))``."""
    return frozenset(host for url in urls if (host := _host_of(url)))


@dataclass(frozen=True)
class FetchResult:
    url: str
    fetched_at: datetime
    http_status: int | None
    outcome: str  # ok, not_found, blocked, limited, rate_limited, error, disallowed
    body: bytes | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"


class PoliteClient:
    def __init__(
        self,
        *,
        allowed_hosts: Iterable[str],
        user_agent: str = USER_AGENT,
        min_delay: float = 8.0,
        jitter: float = 4.0,
        backoffs: tuple[float, ...] = (30.0, 60.0, 120.0),
        max_consecutive_403: int = 5,
        limit_statuses: frozenset[int] = frozenset(),
        cookie: str | None = None,
        cookie_host: str | None = None,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        sleep=time.sleep,
        clock=time.monotonic,
        now=lambda: datetime.now(UTC),
        rng: random.Random | None = None,
    ):
        self.allowed_hosts = frozenset(host.lower() for host in allowed_hosts)
        if not self.allowed_hosts:
            raise ValueError("allowed_hosts is empty: the client could not request anything")
        self.user_agent = user_agent
        self.min_delay = min_delay
        self.jitter = jitter
        self.backoffs = backoffs
        self.max_consecutive_403 = max_consecutive_403
        self.limit_statuses = limit_statuses
        self._cookie = _clean_cookie(cookie)
        self._cookie_host = cookie_host
        if self._cookie and not cookie_host:
            raise ValueError("a cookie needs the one host it may be sent to")
        if cookie_host and cookie_host.lower() not in self.allowed_hosts:
            raise ValueError(f"cookie_host {cookie_host!r} is not in allowed_hosts")
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        # Runs on every response, redirects included, before requests follows the next hop.
        self.session.hooks["response"].append(self._guard_redirect)
        self._sleep, self._clock, self._now = sleep, clock, now
        self._rng = rng or random.Random()
        self._last_request: float | None = None
        self._consecutive_403 = 0
        self._robots: dict[str, Robots] = {}  # or a RobotFileParser (same two methods)
        self.requests_made = 0

    # ------------------------------------------------------------ robots.txt

    def _robots_for(self, url: str) -> Robots:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            self._wait_turn()
            try:
                response = self.session.get(f"{origin}/robots.txt", timeout=self.timeout)
                lines = response.text.splitlines() if response.status_code == 200 else []
            except (requests.RequestException, OffHostError) as exc:
                logger.warning("robots.txt unavailable for %s: %s", origin, exc)
                lines = []
            parser = Robots(lines)
            self._robots[origin] = parser
            delay = parser.crawl_delay(self.user_agent)
            if delay and float(delay) > self.min_delay:
                self.min_delay = float(delay)
        return self._robots[origin]

    def host_allowed(self, url: str) -> bool:
        """Is this an http(s) URL on one of ``allowed_hosts``? (Ports are ignored; a
        ``user@`` prefix can't fool it: the host is what follows the ``@``.)"""
        try:
            scheme = urlsplit(url).scheme
        except ValueError:
            return False
        return scheme in ("http", "https") and _host_of(url) in self.allowed_hosts

    def _guard_redirect(self, response, **_kwargs):
        """Response hook: refuse to follow a redirect to a host that is not allowed."""
        if response.is_redirect:
            try:
                target = urljoin(response.url, response.headers["location"])
            except ValueError:
                target = ""  # unreadable: refused below
            if not self.host_allowed(target):
                host = _host_of(target) or "an invalid URL"
                raise OffHostError(f"redirect to {host} (host not allowed)")
        return response

    def allowed(self, url: str) -> bool:
        if not self.host_allowed(url):  # before robots.txt: that would contact the host too
            return False
        return self._robots_for(url).can_fetch(self.user_agent, url)

    # ------------------------------------------------------------ requests

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            gap = self.min_delay + self._rng.uniform(0, self.jitter)
            remaining = self._last_request + gap - self._clock()
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()
        self.requests_made += 1

    def get(self, url: str) -> FetchResult:
        return self._request("GET", url)

    def post(self, url: str, data: dict, headers: dict | None = None) -> FetchResult:
        return self._request("POST", url, data=data, headers=headers)

    @property
    def logged_in(self) -> bool:
        """Is an account cookie being sent? (A limit answer then likely means it expired.)"""
        return self._cookie is not None

    def _request(self, method: str, url: str, **kwargs) -> FetchResult:
        if not self.host_allowed(url):
            host = _host_of(url) or "an invalid URL"
            error = f"host not allowed: {host}"
            return FetchResult(url, self._now(), None, "disallowed", error=error)
        if not self.allowed(url):
            return FetchResult(url, self._now(), None, "disallowed")
        if self._cookie and urlsplit(url).hostname == self._cookie_host:
            kwargs["headers"] = {**(kwargs.get("headers") or {}), "Cookie": self._cookie}
        attempts = len(self.backoffs) + 1
        for attempt in range(attempts):
            self._wait_turn()
            fetched_at = self._now()
            try:
                response = self.session.request(method, url, timeout=self.timeout, **kwargs)
            except OffHostError as exc:
                return FetchResult(url, fetched_at, None, "disallowed", error=str(exc))
            except requests.RequestException as exc:
                result = FetchResult(url, fetched_at, None, "error", error=str(exc))
            else:
                result = self._classify(url, fetched_at, response)
            if result.outcome not in ("rate_limited", "error") or attempt == attempts - 1:
                return result
            wait = self.backoffs[attempt]
            logger.warning(
                "%s (%s) on %s; backing off %.0f s",
                result.outcome,
                result.error or result.http_status,
                url,
                wait,
            )
            self._sleep(wait)
        raise AssertionError("unreachable")

    def _classify(self, url: str, fetched_at: datetime, response) -> FetchResult:
        status = response.status_code
        if status == 403:
            self._consecutive_403 += 1
            if self._consecutive_403 >= self.max_consecutive_403:
                raise BlockedError(f"{self._consecutive_403} consecutive 403s; last: {url}")
            return FetchResult(url, fetched_at, status, "blocked")
        self._consecutive_403 = 0
        if status == 200:
            return FetchResult(url, fetched_at, status, "ok", body=response.content)
        if status == 404:
            return FetchResult(url, fetched_at, status, "not_found")
        if status in self.limit_statuses:
            return FetchResult(url, fetched_at, status, "limited", error=f"HTTP {status}")
        if status == 429:
            return FetchResult(url, fetched_at, status, "rate_limited")
        return FetchResult(url, fetched_at, status, "error", error=f"HTTP {status}")
