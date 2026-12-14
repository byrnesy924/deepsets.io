"""PoliteClient (src/scrapers/http.py) with a fake session: no network, no real sleeping."""

import pytest

from src.scrapers.http import LIMIT_STATUSES, BlockedError, PoliteClient

ROBOTS = "User-agent: *\nAllow: /\nDisallow: /user/\n"


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"", text: str = ""):
        self.status_code, self.content, self.text = status, body, text


class FakeSession:
    def __init__(self, responses: list[int]):
        self.headers: dict = {}
        self.statuses = list(responses)
        self.calls: list[tuple[str, str]] = []
        self.sent_headers: list[dict] = []

    def get(self, url, timeout):  # robots.txt only
        self.calls.append(("GET", url))
        return FakeResponse(200, text=ROBOTS)

    def request(self, method, url, timeout, **kwargs):
        self.calls.append((method, url))
        self.sent_headers.append(kwargs.get("headers") or {})
        return FakeResponse(self.statuses.pop(0), body=b"<html>ok</html>")


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def __call__(self):
        return self.t


def _client(statuses, **kwargs):
    clock = FakeClock()
    session = FakeSession(statuses)
    client = PoliteClient(session=session, sleep=clock.sleep, clock=clock, jitter=0, **kwargs)
    return client, session, clock


def test_ok_and_honest_user_agent():
    client, session, _ = _client([200])
    result = client.get("https://site.test/tracklist/a/b.html")
    assert result.ok and result.body == b"<html>ok</html>"
    assert "deepsets" in session.headers["User-Agent"]
    assert "Cookie" not in session.headers


def test_waits_between_requests():
    client, _, clock = _client([200, 200], min_delay=8)
    client.get("https://site.test/a")
    client.get("https://site.test/b")
    assert sum(clock.sleeps) >= 16  # robots, a, b: two gaps of 8 s


def test_disallowed_paths_are_never_requested():
    client, session, _ = _client([])
    result = client.get("https://site.test/user/someone/index.html")
    assert result.outcome == "disallowed"
    assert ("GET", "https://site.test/user/someone/index.html") not in session.calls


def test_backs_off_on_429_then_succeeds():
    client, _, clock = _client([429, 503, 200], backoffs=(30, 60))
    result = client.get("https://site.test/a")
    assert result.ok
    assert 30 in clock.sleeps and 60 in clock.sleeps


def test_gives_up_after_backoffs():
    client, _, _ = _client([429, 429, 429], backoffs=(1, 1))
    assert client.get("https://site.test/a").outcome == "rate_limited"


@pytest.mark.parametrize("status", [401, 206, 429])
def test_the_sites_access_limit_is_never_retried(status):
    """1001tracklists answers 401/206 once its anonymous allowance is used (2026-12-09 run)."""
    client, session, clock = _client(
        [status, 200], backoffs=(30, 60), limit_statuses=LIMIT_STATUSES
    )
    result = client.get("https://site.test/a")
    assert (result.outcome, result.http_status) == ("limited", status)
    assert len([c for c in session.calls if c[1] == "https://site.test/a"]) == 1
    assert 30 not in clock.sleeps


def test_server_errors_are_still_retried_with_limit_statuses():
    client, _, _ = _client([503, 200], backoffs=(1,), limit_statuses=LIMIT_STATUSES)
    assert client.get("https://site.test/a").ok


def test_not_found_is_not_retried():
    client, session, _ = _client([404])
    assert client.get("https://site.test/a").outcome == "not_found"
    assert len([c for c in session.calls if c[1] == "https://site.test/a"]) == 1


def test_repeated_403_stops_the_run():
    client, _, _ = _client([403, 403, 403], max_consecutive_403=3)
    assert client.get("https://site.test/a").outcome == "blocked"
    assert client.get("https://site.test/b").outcome == "blocked"
    with pytest.raises(BlockedError):
        client.get("https://site.test/c")


def test_account_cookie_goes_to_its_host_only_and_never_into_the_session():
    client, session, _ = _client(
        [200, 200], cookie="﻿Cookie: guid=abc; sid=xyz\n", cookie_host="site.test"
    )
    assert client.logged_in
    client.post("https://site.test/ajax", data={}, headers={"X": "1"})
    client.get("https://other.test/a")
    assert session.sent_headers[0] == {"X": "1", "Cookie": "guid=abc; sid=xyz"}
    assert "Cookie" not in session.sent_headers[1]
    assert "Cookie" not in session.headers


def test_no_cookie_is_anonymous_and_a_cookie_needs_a_host():
    client, session, _ = _client([200], cookie="  ")
    assert not client.logged_in
    client.get("https://site.test/a")
    assert "Cookie" not in session.sent_headers[0]
    with pytest.raises(ValueError):
        PoliteClient(cookie="guid=abc")


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/user/someone/index.html", False),  # longest match beats an earlier "Allow: /"
        ("/user/public/a", True),  # longer Allow wins
        ("/tracklist/a.html", True),
        ("/search?q=x", False),  # wildcard
        ("/a.php", False),  # "$" anchor
        ("/a.php5", True),
        ("/robots.txt", True),
    ],
)
def test_robots_rules_match_as_rfc_9309_says(path, allowed):
    from src.scrapers.http import Robots

    robots = Robots(
        [
            "# comment",
            "User-agent: *",
            "Allow: /",
            "Disallow: /user/",
            "Allow: /user/public/",
            "Disallow: /*?q=",
            "Disallow: /*.php$",
            "Crawl-delay: 5",
            "",
            "User-agent: otherbot",
            "Disallow: /",
        ]
    )
    agent = "deepsets/1.0 (+https://example.test)"
    assert robots.can_fetch(agent, f"https://s.test{path}") is allowed
    assert robots.crawl_delay("deepsets/1.0") == 5
    assert not robots.can_fetch("OtherBot/2", "https://s.test/tracklist/a.html")


def test_a_group_naming_our_agent_replaces_the_star_group():
    from src.scrapers.http import Robots

    robots = Robots(["User-agent: *", "Disallow: /", "User-agent: deepsets", "Disallow: /x/"])
    assert robots.can_fetch("deepsets/1.0", "https://s.test/a")
    assert not robots.can_fetch("deepsets/1.0", "https://s.test/x/1")
