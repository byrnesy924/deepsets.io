"""PoliteClient (src/scrapers/http.py) with a fake session: no network, no real sleeping."""

import io

import pytest
import requests

from src.scrapers.http import LIMIT_STATUSES, BlockedError, PoliteClient, hosts_of

ROBOTS = "User-agent: *\nAllow: /\nDisallow: /user/\n"


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"", text: str = ""):
        self.status_code, self.content, self.text = status, body, text


class FakeSession:
    def __init__(self, responses: list[int]):
        self.headers: dict = {}
        self.hooks: dict = {"response": []}  # what requests.Session has; PoliteClient adds one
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
    kwargs.setdefault("allowed_hosts", {"site.test"})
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
        [200, 200],
        cookie="﻿Cookie: guid=abc; sid=xyz\n",
        cookie_host="site.test",
        allowed_hosts={"site.test", "other.test"},  # another allowed host still gets no cookie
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
        PoliteClient(allowed_hosts={"site.test"}, cookie="guid=abc")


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


# ------------------------------------------------------------------ allowed hosts


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.test/a",
        "https://site.test.evil.test/a",  # a look-alike: only whole host names match
        "https://sub.site.test/a",  # no wildcard subdomains
        "https://site.test@evil.test/a",  # the host is what follows the @
        "ftp://site.test/a",
        "file:///etc/passwd",
        "//site.test/a",
        "/tracklist/a/b.html",
        "https://[broken/a",
        "",
    ],
)
def test_other_hosts_are_never_requested(url):
    client, session, _ = _client([200])
    result = client.get(url)
    assert result.outcome == "disallowed" and result.error
    assert session.calls == []  # not even a robots.txt request to the other host


def test_host_names_match_ignoring_case_and_port():
    client, session, _ = _client([200], allowed_hosts={"Site.Test"})
    assert client.get("https://SITE.test:8443/a").ok
    assert client.host_allowed("http://site.test/a")


def test_post_to_another_host_is_refused_too():
    client, session, _ = _client([200])
    assert client.post("https://evil.test/ajax", data={}).outcome == "disallowed"
    assert session.calls == []


def test_allowed_is_false_for_other_hosts_without_a_robots_request():
    client, session, _ = _client([])
    assert not client.allowed("https://evil.test/a")
    assert session.calls == []


def test_allowed_hosts_are_required_and_cannot_be_empty():
    with pytest.raises(TypeError):
        PoliteClient()
    with pytest.raises(ValueError):
        PoliteClient(allowed_hosts=set())


def test_the_cookie_host_must_be_an_allowed_host():
    with pytest.raises(ValueError):
        PoliteClient(allowed_hosts={"site.test"}, cookie="guid=abc", cookie_host="evil.test")


def test_hosts_of():
    assert hosts_of("https://www.example.test/a", "http://other.test:81/b") == {
        "www.example.test",
        "other.test",
    }


# Redirects need a real requests.Session (its own redirect handling and hooks); an adapter
# answers from a table instead of the network and records what was asked for.
class TableAdapter(requests.adapters.BaseAdapter):
    def __init__(self, routes: dict):
        super().__init__()
        self.routes, self.requested = routes, []

    def send(self, request, **kwargs):
        self.requested.append(request.url)
        status, headers, body = self.routes[request.url]
        response = requests.Response()
        response.status_code, response.url, response.request = status, request.url, request
        response.headers.update(headers)
        response._content = body
        response.raw = io.BytesIO(body)
        return response

    def close(self):
        pass


def _redirecting_client(routes):
    adapter = TableAdapter({"https://site.test/robots.txt": (200, {}, ROBOTS.encode()), **routes})
    session = requests.Session()
    session.mount("https://", adapter)
    clock = FakeClock()
    client = PoliteClient(
        allowed_hosts={"site.test"}, session=session, sleep=clock.sleep, clock=clock, jitter=0
    )
    return client, adapter


def test_a_redirect_to_another_host_is_not_followed():
    client, adapter = _redirecting_client(
        {
            "https://site.test/a": (302, {"Location": "https://evil.test/steal"}, b""),
            "https://evil.test/steal": (200, {}, b"<html>evil</html>"),
        }
    )
    result = client.get("https://site.test/a")
    assert result.outcome == "disallowed" and "evil.test" in result.error
    assert adapter.requested == ["https://site.test/robots.txt", "https://site.test/a"]


def test_a_scheme_relative_redirect_to_another_host_is_not_followed():
    client, adapter = _redirecting_client(
        {"https://site.test/a": (301, {"Location": "//evil.test/steal"}, b"")}
    )
    assert client.get("https://site.test/a").outcome == "disallowed"
    assert not any("evil.test" in url for url in adapter.requested)


def test_a_redirect_within_the_allowed_hosts_is_followed():
    client, adapter = _redirecting_client(
        {
            "https://site.test/a": (301, {"Location": "/b"}, b""),
            "https://site.test/b": (200, {}, b"<html>ok</html>"),
        }
    )
    result = client.get("https://site.test/a")
    assert result.ok and result.body == b"<html>ok</html>"


def test_an_unreadable_redirect_target_fails_closed():
    client, adapter = _redirecting_client(
        {"https://site.test/a": (302, {"Location": "https://[broken/x"}, b"")}
    )
    result = client.get("https://site.test/a")
    assert result.outcome == "disallowed" and "invalid URL" in result.error
    assert adapter.requested == ["https://site.test/robots.txt", "https://site.test/a"]
