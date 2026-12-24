from datetime import UTC, datetime, timedelta

import boto3
import pytest
from moto import mock_aws

from src.chat.events import Usage
from src.chat.limits import (
    DynamoLimits,
    DynamoStrikes,
    LimitSettings,
    MemoryStrikes,
    client_key,
)
from src.chat.request import RequestError

TABLE = "deepsets-chat"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 6, 14, 30, 15, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture
def dynamodb(monkeypatch):
    """Fake AWS (moto) with the same table shape as infra/chat; never a real account."""
    for name, value in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                        "AWS_DEFAULT_REGION": "eu-west-2"}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-2")
        client.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield client


@pytest.fixture
def clock():
    return Clock()


def limits(dynamodb, clock, **settings):
    return DynamoLimits(TABLE, LimitSettings(**settings), client=dynamodb, clock=clock)


def test_five_a_minute_then_429_until_the_next_minute(dynamodb, clock):
    checks = limits(dynamodb, clock)
    for _ in range(5):
        checks.count_question("visitor")
    with pytest.raises(RequestError) as err:
        checks.count_question("visitor")
    assert (err.value.code, err.value.status, err.value.retry_after) == ("rate_limited", 429, 45)

    clock.now += timedelta(seconds=45)  # 14:31:00, a new minute
    checks.count_question("visitor")


def test_visitors_are_counted_separately(dynamodb, clock):
    checks = limits(dynamodb, clock, per_minute=1)
    checks.count_question("a")
    checks.count_question("b")


def test_daily_limit_resets_at_midnight_utc(dynamodb, clock):
    checks = limits(dynamodb, clock, per_day=2)
    checks.count_question("v")
    clock.now += timedelta(minutes=5)
    checks.count_question("v")
    clock.now += timedelta(minutes=5)
    with pytest.raises(RequestError) as err:
        checks.count_question("v")
    midnight = datetime(2026, 12, 7, tzinfo=UTC)
    assert err.value.retry_after == int((midnight - clock.now).total_seconds())


def test_counters_expire_on_their_own(dynamodb, clock):
    limits(dynamodb, clock).count_question("v")
    items = dynamodb.scan(TableName=TABLE)["Items"]
    assert all("expires_at" in item for item in items)
    assert len(items) == 2  # the minute and the day counter


def test_spend_cap(dynamodb, clock):
    checks = limits(dynamodb, clock, daily_cap_usd=0.0001)  # 100 micro-dollars
    checks.check_budget()  # nothing spent yet
    checks.record_usage(Usage(input_tokens=500, output_tokens=100))  # 50 + 50 micro-dollars
    with pytest.raises(RequestError) as err:
        checks.check_budget()
    assert (err.value.code, err.value.status) == ("over_budget", 503)
    clock.now += timedelta(days=1)
    checks.check_budget()  # a new day


def test_cost_in_whole_micro_dollars():
    settings = LimitSettings(input_usd_per_mtok=0.10, output_usd_per_mtok=0.50)
    assert settings.cost_usd_micros(Usage(42, 42)) == 26  # 4.2 + 21 = 25.2, rounded up
    assert settings.cost_usd_micros(Usage(1_000_000, 0)) == 100_000  # $0.10


def test_settings_from_environment(monkeypatch):
    monkeypatch.setenv("CHAT_RATE_PER_MINUTE", "9")
    monkeypatch.setenv("CHAT_DAILY_CAP_USD", "2.5")
    settings = LimitSettings.from_env()
    assert (settings.per_minute, settings.per_day, settings.daily_cap_usd) == (9, 60, 2.5)


def test_client_key_is_a_keyed_hash_not_the_ip():
    key = client_key("203.0.113.7", "secret")
    assert len(key) == 16 and "203" not in key
    assert key == client_key("203.0.113.7", "secret")
    assert key != client_key("203.0.113.7", "another secret")
    assert key != client_key("203.0.113.8", "secret")


def test_ipv6_visitors_are_one_client_per_64():
    same_network = client_key("2001:db8:1:2::a", "s"), client_key("2001:db8:1:2:ffff::1", "s")
    assert same_network[0] == same_network[1]
    assert client_key("2001:db8:1:3::a", "s") != same_network[0]


# --- off-topic lockout -------------------------------------------------------------------------


@pytest.fixture(params=["dynamo", "memory"])
def strikes(request, clock):
    """Both stores must behave the same (MemoryStrikes stands in for Dynamo locally)."""
    if request.param == "memory":
        return MemoryStrikes(LimitSettings(), clock=clock)
    dynamodb = request.getfixturevalue("dynamodb")
    return DynamoStrikes(TABLE, LimitSettings(), client=dynamodb, clock=clock)


def test_three_strikes_lock_the_visitor_out_for_24_hours(strikes, clock):
    for expected in range(3):
        assert strikes.check("visitor") == expected
        strikes.record("visitor")
    with pytest.raises(RequestError) as err:
        strikes.check("visitor")
    assert (err.value.code, err.value.status) == ("locked_out", 403)
    assert err.value.retry_after == 24 * 3600
    assert strikes.check("someone else") == 0

    clock.now += timedelta(hours=24)
    assert strikes.check("visitor") == 0


def test_strikes_only_clear_after_24_hours_without_one(strikes, clock):
    strikes.record("visitor")
    clock.now += timedelta(hours=23)
    strikes.record("visitor")  # pushes the expiry to 24 h from now
    clock.now += timedelta(hours=23)
    assert strikes.check("visitor") == 2
    clock.now += timedelta(hours=1)
    assert strikes.check("visitor") == 0
    strikes.record("visitor")  # an expired count starts again at 1, even before TTL deletes it
    assert strikes.check("visitor") == 1


def test_lockout_settings_from_environment(monkeypatch):
    assert LimitSettings.from_env().off_topic_lockout is False  # off unless switched on
    monkeypatch.setenv("CHAT_OFF_TOPIC_LOCKOUT", "on")
    monkeypatch.setenv("CHAT_OFF_TOPIC_LIMIT", "1")
    monkeypatch.setenv("CHAT_LOCKOUT_HOURS", "2")
    settings = LimitSettings.from_env()
    assert (settings.off_topic_lockout, settings.off_topic_limit, settings.lockout_hours) == (
        True, 1, 2,
    )  # fmt: skip
