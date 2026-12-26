"""Bronze store and the scrape / seed / reparse steps end to end, on saved pages and a fake
client (no network)."""

import gzip
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from src.scrapers import cli
from src.scrapers.bronze_store import MANIFEST, BronzeStore, RunRef
from src.scrapers.http import FetchResult
from src.scrapers.platforms import get_platform
from src.scrapers.sites import onethousandone
from src.storage import LocalStorage
from src.utils.data_loading import load_bronze_set_lists

FIXTURES = Path(__file__).parent / "fixtures" / "scrapers"
PLATFORM = get_platform("BoilerRoom")
SET_ID = "1001tracklists:1qp11qkk"


def _bytes(name: str) -> bytes:
    return gzip.open(FIXTURES / name, "rb").read()


class FakeClient:
    """Serves the listing (the 15 sets of the saved index page, as one AJAX response) and the
    saved set page; every other set page is a 404."""

    def __init__(self, now):
        self.now = now
        self.gets: list[str] = []
        self.posts: list[dict] = []

    def get(self, url):
        self.gets.append(url)
        if "/tracklist/1qp11qkk/" in url:
            body = _bytes("1001tl_set_1qp11qkk.html.gz")
            return FetchResult(url, self.now(), 200, "ok", body=body)
        return FetchResult(url, self.now(), 404, "not_found")

    def post(self, url, data, headers=None):
        self.posts.append(data)
        listing = _bytes("1001tl_index_boiler_room_p1.html.gz").decode("utf-8")
        body = json.dumps({"success": True, "data": listing}).encode()
        return FetchResult(url, self.now(), 200, "ok", body=body)


class Clock:
    def __init__(self, start):
        self.t = start

    def __call__(self):
        self.t += timedelta(seconds=1)
        return self.t


@pytest.fixture
def store(tmp_path):
    return BronzeStore(LocalStorage(tmp_path))


def test_html_is_immutable(store):
    when = datetime(2026, 12, 6, tzinfo=UTC)
    key = store.put_html("s", "abc", when, b"first")
    assert store.put_html("s", "abc", when, b"second") == key
    assert store.read_html(key) == "first"
    assert key == "bronze/html/site=s/set_id=abc/fetched=20261206T000000Z.html.gz"
    assert store.fetched_at_from_key(key) == when


def test_failing_quality_blocks_the_commit(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    result = cli.scrape(store, FakeClient(clock), PLATFORM, max_fetches=150, now=clock)
    # 15 sets listed; the fake has only one page, so 14 fetches are 404s: 1/15 ok.
    assert result.counts["discovered"] == 15 and result.counts["fetchFailed"] == 14
    fetch = next(c for c in result.quality["checks"] if c["name"] == "fetch_success_rate")
    assert (fetch["level"], fetch["passed"]) == ("critical", False)
    assert not result.committed
    assert store.committed_runs("1001tracklists", "BoilerRoom") == []
    assert store.storage.get(result.run.key("quality.json")) is not None  # kept for diagnosis


def _scrape_one(store, clock):
    """Fetch just the set the fake serves (forced to the front, cap 1)."""
    return cli.scrape(
        store, FakeClient(clock), PLATFORM, max_fetches=1, force=frozenset({SET_ID}), now=clock
    )


def test_scrape_flow(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    client = FakeClient(clock)
    first = cli.scrape(store, client, PLATFORM, max_fetches=1, force=frozenset({SET_ID}), now=clock)
    assert first.committed
    # The whole listing in one request, from the newest set.
    assert len(client.posts) == 1 and not client.gets[:-1]
    assert (client.posts[0]["pos"], client.posts[0]["count"]) == (0, 10_000_000)
    assert first.counts["discoveryStopReason"] == "end_of_listing"
    assert [r.run_id for r in store.committed_runs("1001tracklists", "BoilerRoom")] == [
        first.run.run_id
    ]
    view = store.current_view("1001tracklists", "BoilerRoom")
    assert list(view["sets"]["set_id"]) == [SET_ID]
    assert len(view["tracklists"]) == 24 and len(view["set_links"]) == 3

    def decision_at(days_later: int):
        when = Clock(clock.t + timedelta(days=days_later))
        decisions, _ = cli.plan_run(store, FakeClient(when), PLATFORM, now=when)
        d = next(d for d in decisions if d.ref.set_id == SET_ID)
        return d.action, d.reason

    # The set (2026-11-10) is 26 days old with one "Artist - ID" track.
    assert decision_at(0) == ("skip", "recent_wait")  # < 30 days old, fetched < 7 days ago
    assert decision_at(8) == ("skip", "open_ids_wait")  # now 34 days old: monthly
    assert decision_at(31) == ("refetch", "open_ids_30d")


# The site's bot check, as the legacy scraper cached it (HTTP 200, no tracklist).
CHALLENGE = (
    '<html><head><link rel="canonical" href="https://www.1001tracklists.com/tracklist/zz9/'
    'x-2024-06-22.html"></head><body>Please wait, you will be forwarded to the requested page'
    "</body></html>"
)


class ChallengeClient(FakeClient):
    def get(self, url):
        result = super().get(url)
        if "/tracklist/" in url:
            return FetchResult(url, self.now(), 200, "ok", body=CHALLENGE.encode())
        return result


def test_bot_check_pages_are_not_stored_and_stop_the_run(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    client = ChallengeClient(clock)
    result = cli.scrape(store, client, PLATFORM, now=clock)
    tracklist_gets = [u for u in client.gets if "/tracklist/" in u]
    assert len(tracklist_gets) == cli.MAX_CONSECUTIVE_CHALLENGES  # stopped early
    assert result.counts["parsed"] == 0 and not result.committed
    assert store.storage.list("bronze/html/") == []


def test_uncommitted_run_is_invisible(store):
    run = RunRef("1001tracklists", "BoilerRoom", "20261206T000000Z")
    store.write_table(run, "sets", [])
    assert store.committed_runs("1001tracklists", "BoilerRoom") == []


def test_seed_cache_and_reparse(store, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    page = cache / "Funk Tribu @ Ghent, Boiler Room.html"
    page.write_bytes(_bytes("1001tl_set_1v5fbbtk.html.gz"))  # cp1252, as the legacy cache
    stamp = datetime(2024, 10, 20, tzinfo=UTC).timestamp()
    os.utime(page, (stamp, stamp))
    (cache / "not a set.html").write_text("<html></html>")
    (cache / "bot check.html").write_text(CHALLENGE)

    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    seeded = cli.seed_cache(store, PLATFORM, cache, now=clock)
    assert seeded.committed and seeded.counts["fromCache"] == 1
    sets = store.current_view("1001tracklists", "BoilerRoom")["sets"]
    assert list(sets["set_id"]) == ["1001tracklists:1v5fbbtk"]
    assert sets["fetched_at"].iloc[0] == datetime(2024, 10, 20, tzinfo=UTC)
    html_key = sets["source_html_key"].iloc[0]
    assert "set_id=1v5fbbtk/fetched=20241020T000000Z" in html_key
    assert "Funk Tribu" in store.read_html(html_key)  # stored re-encoded as UTF-8

    again = cli.reparse(store, PLATFORM, now=clock)
    assert again.committed and again.counts["parsed"] == 1
    view = store.current_view("1001tracklists", "BoilerRoom")
    assert view["sets"]["run_id"].iloc[0] == again.run.run_id  # reparse wins the tie
    assert len(view["tracklists"]) == 17


def test_clean_job_reader(store, tmp_path):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    _scrape_one(store, clock)
    df, manifests = load_bronze_set_lists(tmp_path)
    assert list(df.columns[:6]) == ["TrackName", "Artist", "Genre", "Number", "DJ", "Date"]
    assert len(df) == 24
    first = df.iloc[0]
    assert (first["TrackName"], first["DJ"], first["Date"], first["Number"]) == (
        "Crazy P - Like A Fool",
        "Channel Tres",
        "2026-11-10",
        1,
    )
    assert first["platform"] == "BoilerRoom" and first["set_id"] == SET_ID
    assert len(manifests) == 1 and manifests[0].name == MANIFEST and manifests[0].is_file()


def test_clean_job_reader_reads_s3_bronze(store, tmp_path):
    """The same bronze in S3 (what the AWS scraper writes) loads exactly like local bronze."""
    import boto3
    from moto import mock_aws

    from src.storage import S3Storage

    _scrape_one(store, Clock(datetime(2026, 12, 6, tzinfo=UTC)))
    local, _ = load_bronze_set_lists(tmp_path)
    with mock_aws():
        client = boto3.client("s3", region_name="eu-west-2")
        client.create_bucket(
            Bucket="bronze", CreateBucketConfiguration={"LocationConstraint": "eu-west-2"}
        )
        s3 = S3Storage("bronze", client=client)
        for key in store.storage.list("bronze/"):
            s3.put(key, store.storage.get(key), content_type="application/octet-stream")
        df, manifests = load_bronze_set_lists(tmp_path / "unused", storage=s3)
    pd.testing.assert_frame_equal(df, local)
    assert manifests == [f"s3://bronze/{k}" for k in s3_manifest_keys(store)]


def s3_manifest_keys(store):
    return [k for k in store.storage.list("bronze/") if k.endswith(MANIFEST)]


class LimitedClient(FakeClient):
    """The site's access limit on the listing request."""

    def post(self, url, data, headers=None):
        self.posts.append(data)
        body = {"success": False, "message": "You have reached our access limit. Please create"}
        return FetchResult(url, self.now(), 200, "ok", body=json.dumps(body).encode())


def test_access_limit_on_the_listing_stops_before_any_page(store):
    """Page requests hit the same limit as the listing (2026-12-09 run), so none are made."""
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    assert _scrape_one(store, clock).committed  # 15 listed, 1 fetched, 14 in the backlog
    client = LimitedClient(clock)
    result = cli.scrape(store, client, PLATFORM, max_fetches=2, now=clock)
    assert len(client.posts) == 1  # no retrying against the limit
    assert not [u for u in client.gets if "/tracklist/" in u]
    assert result.counts["discoveryStopReason"] == "access_limit"
    assert result.committed and result.limit_reached.startswith("listing request")
    assert result.requests == 1
    check = next(c for c in result.quality["checks"] if c["name"] == "site_limit_reached")
    assert (check["level"], check["passed"]) == ("warning", False)


class QuotaClient(FakeClient):
    """Answers ``allowance`` set pages, then 401 like 1001tracklists (every page is served)."""

    def __init__(self, now, allowance):
        super().__init__(now)
        self.allowance = allowance

    def get(self, url):
        self.gets.append(url)
        if len(self.gets) > self.allowance:
            return FetchResult(url, self.now(), 401, "limited", error="HTTP 401")
        body = _bytes("1001tl_set_1qp11qkk.html.gz")
        return FetchResult(url, self.now(), 200, "ok", body=body)


def test_page_limit_stops_the_run_and_commits_what_was_fetched(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    client = QuotaClient(clock, allowance=3)
    result = cli.scrape(store, client, PLATFORM, max_fetches=10, now=clock)
    assert len(client.gets) == 4  # 3 pages, then one 401, then stop
    assert result.committed and result.counts["fetched"] == 3
    assert result.limit_reached.startswith("HTTP 401 on page 4 of 10")
    assert result.requests == 5  # listing + 4 pages
    rate = next(c for c in result.quality["checks"] if c["name"] == "fetch_success_rate")
    assert rate["passed"]  # the 401 is the quota answer, not a failed page


def test_onclick_link_is_used_when_the_title_link_is_missing():
    html = (
        '<div class="bItm action oItm" data-id="abc123" onclick="window.open('
        "'/tracklist/abc123/dj-boiler-room-2026-01-01.html', '_self');\">"
        '<img alt="DJ @ Boiler Room 2026-01-01 Artwork"></div>'
    )
    (entry,) = onethousandone.parse_index(html, "BoilerRoom")
    assert entry.set_url == (
        "https://www.1001tracklists.com/tracklist/abc123/dj-boiler-room-2026-01-01.html"
    )
    assert entry.set_title == "DJ @ Boiler Room 2026-01-01"


def test_backlog_carries_unfetched_sets_to_the_next_run(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    first = _scrape_one(store, clock)  # 15 listed, 1 fetched, 14 over the cap
    assert first.committed
    # Next run: the walk yields nothing (e.g. access limit), yet the 14 are still planned.
    decisions, _ = cli.plan_run(
        store, None, PLATFORM, now=clock, discovery=onethousandone.Discovery([], "access_limit")
    )
    new = [d for d in decisions if d.reason == "new"]
    assert len(new) == 14 and SET_ID not in {d.ref.set_id for d in new}


def test_seed_index_from_saved_listing(store, tmp_path):
    saved = tmp_path / "index.html"
    saved.write_bytes(_bytes("1001tl_index_boiler_room_p1.html.gz"))
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    result = cli.seed_index(store, PLATFORM, saved, now=clock)
    assert result.committed and result.counts["discovered"] == 15
    assert result.counts["fetched"] == 0
    assert len(cli.backlog(store, PLATFORM, exclude=set())) == 15


def test_every_station_is_one_listing_request_by_source_id():
    from src.scrapers.platforms import PLATFORMS, get_platforms

    assert [p.platform for p in get_platforms(["all"])] == [p.platform for p in PLATFORMS]
    assert [p.platform for p in get_platforms(["kioskradio", "ADE"])] == ["KioskRadio", "ADE"]
    for platform in PLATFORMS:
        assert f"/source/{platform.source_id}/" in platform.index_url
        request = onethousandone.listing_request(platform, 5)
        assert request["idScrollObject"] == platform.source_id
    assert len({p.source_id for p in PLATFORMS}) == len({p.platform for p in PLATFORMS}) == 6


def test_a_set_listed_by_two_stations_is_one_row(store, tmp_path):
    from src.utils.data_loading import load_bronze_sources

    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    for name in ("BoilerRoom", "ADE"):  # the fake lists the same sets under both
        cli.scrape(
            store,
            FakeClient(clock),
            get_platform(name),
            max_fetches=1,
            force=frozenset({SET_ID}),
            now=clock,
        )
    df, manifests = load_bronze_sources(
        [("1001tracklists", "BoilerRoom"), ("1001tracklists", "ADE")], tmp_path
    )
    assert len(df) == 24 and set(df["platforms"]) == {"ADE|BoilerRoom"}
    assert len(manifests) == 2


def _as_state_machine(store, clock, client_factory, platform="BoilerRoom", **plan_args):
    """Run the Lambda handlers the way Step Functions does: JSON between every step, a new
    client per call (a cold Lambda each time)."""
    from src.scrapers import aws_lambda

    event = {"platform": platform, **plan_args}
    state = json.loads(json.dumps(aws_lambda.plan(event, store=store, client=client_factory())))
    steps = 0
    while not state["done"]:
        state = aws_lambda.fetch(state, store=store, client=client_factory())
        state = json.loads(json.dumps(state))
        steps += 1
    return state, steps, aws_lambda


def test_lambda_steps_give_the_same_run_as_a_local_scrape(store, tmp_path):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    state, steps, aws_lambda = _as_state_machine(
        store, clock, lambda: FakeClient(clock), max_fetches=1, force=["1qp11qkk"]
    )
    assert steps == 1 and state["cursor"] == 1 and state["aborted"] is None
    summary = aws_lambda.commit(state, store=store)
    assert summary["committed"] and summary["counts"]["parsed"] == 1
    view = store.current_view("1001tracklists", "BoilerRoom")
    assert list(view["sets"]["set_id"]) == [SET_ID] and len(view["tracklists"]) == 24
    index = store.all_rows("1001tracklists", "BoilerRoom", "set_index")
    assert len(index) == 15  # written by the plan step, kept by the commit


def test_lambda_streak_survives_cold_starts_and_failed_runs_raise(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    state, steps, aws_lambda = _as_state_machine(store, clock, lambda: ChallengeClient(clock))
    assert steps == cli.MAX_CONSECUTIVE_CHALLENGES and "in a row" in state["aborted"]
    with pytest.raises(aws_lambda.RunNotCommitted, match="run_completed"):
        aws_lambda.commit(state, store=store)
    assert store.committed_runs("1001tracklists", "BoilerRoom") == []


def test_lambda_commit_reports_requests_and_the_limit(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    quota = QuotaClient(clock, allowance=2)  # one client: the site counts per visitor
    state, steps, aws_lambda = _as_state_machine(store, clock, lambda: quota, max_fetches=10)
    assert steps == 3 and state["limit_reached"].startswith("HTTP 401 on page 3")
    summary = aws_lambda.commit(state, store=store)  # does not raise: the 2 pages are kept
    assert summary["committed"] and summary["counts"]["parsed"] == 2
    assert summary["requests"] == 4 and summary["limitReached"] == state["limit_reached"]


def test_recover_commits_the_good_pages_of_an_uncommitted_run(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    state = cli.plan_step(store, FakeClient(clock), PLATFORM, max_fetches=10, now=clock)
    quota = QuotaClient(clock, allowance=3)
    while not state.done:
        state = cli.fetch_step(store, quota, state, now=clock)
    # Not committed (like the 2026-12-08 run, before a limit stop kept its pages).
    assert store.committed_runs("1001tracklists", "BoilerRoom") == []
    quota_gets = len(quota.gets)
    result = cli.recover(store, PLATFORM, state.run_id, now=clock)
    assert result.committed and result.counts["parsed"] == 3 and result.counts["fetchFailed"] == 0
    assert len(quota.gets) == quota_gets  # no requests
    assert result.run.run_id != state.run_id
    with pytest.raises(ValueError, match="committed"):
        cli.recover(store, PLATFORM, result.run.run_id, now=clock)


def test_budget_is_shared_across_platforms_and_the_limit_stops_the_rest(tmp_path, monkeypatch):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))

    class CountingQuota(QuotaClient):
        requests_made = 0

    big = CountingQuota(clock, allowance=100)
    monkeypatch.setattr(cli, "tracklists_client", lambda cookie=None: big)
    args = ["run", "--platform", "BoilerRoom", "Mixmag", "--root", str(tmp_path), "--anonymous"]
    assert cli.main([*args, "--budget", "10"]) == 0
    assert len(big.posts) + len(big.gets) == 10  # 1 + 4 pages each (10 // 2 - 1)

    small = CountingQuota(clock, allowance=2)
    monkeypatch.setattr(cli, "tracklists_client", lambda cookie=None: small)
    assert cli.main([*args, "--budget", "40"]) == 0
    assert len(small.posts) == 1 and len(small.gets) == 3  # Mixmag never asked


def test_a_limit_while_logged_in_says_the_cookie_may_have_expired(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))

    class LoggedInQuota(QuotaClient):
        logged_in = True

    client = LoggedInQuota(clock, allowance=1)
    result = cli.scrape(store, client, PLATFORM, max_fetches=5, now=clock)
    assert result.committed and "probably expired" in result.limit_reached


def test_lambda_reads_the_cookie_from_ssm(monkeypatch):
    import boto3
    from moto import mock_aws

    from src.scrapers import aws_lambda

    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-2")
    monkeypatch.setenv("COOKIE_PARAMETER", "/deepsets/scraper/1001tracklists-cookie")
    with mock_aws():
        assert aws_lambda._cookie() is None  # no parameter yet: anonymous
        boto3.client("ssm").put_parameter(
            Name="/deepsets/scraper/1001tracklists-cookie", Value="guid=abc", Type="SecureString"
        )
        assert aws_lambda._cookie() == "guid=abc"
    monkeypatch.delenv("COOKIE_PARAMETER")
    assert aws_lambda._cookie() is None


def test_a_warm_anonymous_lambda_picks_up_a_cookie_created_later(monkeypatch):
    import boto3
    from moto import mock_aws

    from src.scrapers import aws_lambda

    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-2")
    monkeypatch.setenv("COOKIE_PARAMETER", "/deepsets/scraper/1001tracklists-cookie")
    monkeypatch.setattr(aws_lambda, "_client", None)
    with mock_aws():
        first = aws_lambda._get_client()
        assert not first.logged_in and aws_lambda._get_client() is first  # still no parameter
        boto3.client("ssm").put_parameter(
            Name="/deepsets/scraper/1001tracklists-cookie", Value="guid=abc", Type="SecureString"
        )
        second = aws_lambda._get_client()
        assert second.logged_in and aws_lambda._get_client() is second  # kept once logged in


def _check(result, name):
    return next((c for c in result.quality["checks"] if c["name"] == name), None)


def test_a_run_is_compared_with_the_previous_runs(store):
    clock = Clock(datetime(2026, 12, 6, tzinfo=UTC))
    first = _scrape_one(store, clock)
    assert _check(first, "discovery_count_drop") is None  # nothing to compare with yet
    assert _check(first, "unchanged_refetches")["detail"] == "0/0 re-fetched sets unchanged; 1 new"
    clock.t += timedelta(days=1)
    second = _scrape_one(store, clock)  # the same page again: same tracklist_hash
    assert _check(second, "unchanged_refetches")["detail"] == (
        "1/1 re-fetched sets unchanged; 0 new"
    )
    drop = _check(second, "discovery_count_drop")
    assert drop["passed"] and drop["detail"] == "15 sets vs 15 in the last full listing"


def test_a_shrunken_full_listing_is_a_warning():
    from src.scrapers.quality import run_checks

    def quality(stop, discovered):
        return run_checks(
            mode="incremental",
            discovered=discovered,
            fetch_log=[],
            parsed=[],
            discovery_stop=stop,
            previous_discovered=100,
        )

    shrunk = quality("end_of_listing", 90)
    drop = next(c for c in shrunk["checks"] if c["name"] == "discovery_count_drop")
    assert (drop["level"], drop["passed"], shrunk["status"]) == ("warning", False, "pass")
    assert quality("end_of_listing", 96)["warnings"] == 0
    # A partial walk finds fewer sets by design: not compared.
    assert all(c["name"] != "discovery_count_drop" for c in quality("count_reached", 10)["checks"])
