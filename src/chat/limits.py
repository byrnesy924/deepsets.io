"""Per-visitor rate limits and the global daily spend cap (contract 6.4, 6.6 #8), in DynamoDB.

Table `deepsets-chat` (infra/chat), one key `pk`, items told apart by prefix:

    rate#<client>#m#<YYYYMMDDHHMM>   count       questions this minute     expires after 1 hour
    rate#<client>#d#<YYYYMMDD>       count       questions today           expires after 2 days
    rate#<client>#f#<YYYYMMDDHHMM>   count       feedback this minute      expires after 1 hour
    spend#<YYYYMMDD>                 usd_micros  model spend today (UTC)   expires after 90 days
    feedback#<messageId>             rating...   one per answer, replaced  expires after 1 year
                                                 on re-send (src/chat/feedback.py)
    strike#<client>                  count       off-topic questions       expires lockout_hours
                                                 (the triage agent's call) after the latest one

Every counter changes with ONE atomic UpdateItem (`ADD` + a condition), never read-then-write,
so two Lambdas serving the same visitor at once can't both slip under the limit.

<client> is HMAC-SHA256(origin secret, IP), cut to 16 hex characters: never the raw IP, and not
a plain hash (all IPv4 addresses can be hashed in minutes; an HMAC needs the key). IPv6 uses
the /64 prefix, since one person holds a whole /64.

**Changing the limits** (see docs/pipeline_map.md, section E): environment variables on the chat
Lambda, set in infra/chat (Terraform), defaults below:
    CHAT_RATE_PER_MINUTE=5  CHAT_RATE_PER_DAY=60  CHAT_DAILY_CAP_USD=1.00
    CHAT_PRICE_INPUT_PER_MTOK, CHAT_PRICE_OUTPUT_PER_MTOK  (the model's $ per million tokens)
    CHAT_OFF_TOPIC_LOCKOUT=off  CHAT_OFF_TOPIC_LIMIT=3  CHAT_LOCKOUT_HOURS=24

**Off-topic lockout** (the toggle is CHAT_OFF_TOPIC_LOCKOUT, `on` in infra/chat): each question
the triage agent calls off_topic is a strike. Strikes never reset on an on-topic question; each
one pushes the expiry to `lockout_hours` after it, so they clear only after that long with no
off-topic question. At `off_topic_limit` strikes the visitor is refused (403 locked_out) until
the expiry, i.e. `lockout_hours` after the strike that locked them out.
"""

import hashlib
import hmac
import ipaddress
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import boto3

from src.chat.events import Usage
from src.chat.request import RequestError


@dataclass(frozen=True)
class LimitSettings:
    per_minute: int = 5
    per_day: int = 60
    feedback_per_minute: int = 10
    daily_cap_usd: float = 1.00
    # Prices for turning token usage into dollars. Defaults: Claude Haiku 5.5 list prices; set
    # them to the real model's when the AI-engineering feature picks one (design doc TODO 11).
    input_usd_per_mtok: float = 0.10
    output_usd_per_mtok: float = 0.50
    off_topic_lockout: bool = False  # the toggle: Terraform turns it on for the Lambda
    off_topic_limit: int = 3
    lockout_hours: int = 24

    @classmethod
    def from_env(cls) -> "LimitSettings":
        env, default = os.environ.get, cls()
        return cls(
            per_minute=int(env("CHAT_RATE_PER_MINUTE", default.per_minute)),
            per_day=int(env("CHAT_RATE_PER_DAY", default.per_day)),
            feedback_per_minute=int(env("CHAT_FEEDBACK_PER_MINUTE", default.feedback_per_minute)),
            daily_cap_usd=float(env("CHAT_DAILY_CAP_USD", default.daily_cap_usd)),
            input_usd_per_mtok=float(env("CHAT_PRICE_INPUT_PER_MTOK", default.input_usd_per_mtok)),
            output_usd_per_mtok=float(
                env("CHAT_PRICE_OUTPUT_PER_MTOK", default.output_usd_per_mtok)
            ),
            off_topic_lockout=env("CHAT_OFF_TOPIC_LOCKOUT", "off").strip().lower()
            in ("on", "true", "1"),
            off_topic_limit=int(env("CHAT_OFF_TOPIC_LIMIT", default.off_topic_limit)),
            lockout_hours=int(env("CHAT_LOCKOUT_HOURS", default.lockout_hours)),
        )

    def cost_usd_micros(self, usage: Usage) -> int:
        """Whole micro-dollars (no float drift in the stored total), rounded up."""
        usd = (
            usage.input_tokens * self.input_usd_per_mtok
            + usage.output_tokens * self.output_usd_per_mtok
        ) / 1_000_000
        return math.ceil(usd * 1_000_000)


def client_key(ip: str, secret: str) -> str:
    """A stable, non-reversible id for a visitor's network (IPv6: its /64)."""
    try:
        address = ipaddress.ip_address(ip.strip())
        if address.version == 6:
            ip = str(ipaddress.ip_network(f"{address}/64", strict=False).network_address)
        else:
            ip = str(address)
    except ValueError:
        pass  # not an IP (local tests): hash it as given
    return hmac.new(secret.encode(), ip.encode(), hashlib.sha256).hexdigest()[:16]


def _epoch(moment: datetime) -> str:
    return str(int(moment.timestamp()))


class DynamoLimits:
    """The checks a turn must pass before streaming, and the spend it records afterwards.

    Blocking (network calls): the app runs these in a worker thread.
    """

    def __init__(
        self,
        table: str,
        settings: LimitSettings,
        *,
        client: Any | None = None,  # a boto3 DynamoDB client (tests pass a fake)
        clock: Callable[[], datetime] | None = None,  # returns "now" (tests pass a fixed time)
    ):
        self.table = table
        self.settings = settings
        self.client = client or boto3.client("dynamodb")
        self.clock = clock or (lambda: datetime.now(UTC))

    # --- before the turn -------------------------------------------------------------------
    def check_budget(self) -> None:
        """Refuse (503 over_budget) once today's spend has reached the cap."""
        item = self.client.get_item(
            TableName=self.table,
            Key={"pk": {"S": f"spend#{self.clock():%Y%m%d}"}},
            ConsistentRead=True,
        ).get("Item")
        spent = int(item["usd_micros"]["N"]) if item else 0
        if spent >= self.settings.daily_cap_usd * 1_000_000:
            raise RequestError("over_budget", 503, "Chat is resting for today.")

    def count_question(self, client: str) -> None:
        """Count one question for this visitor, or refuse (429 rate_limited) at the limit."""
        now = self.clock()
        next_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        self._count([
            (f"rate#{client}#m#{now:%Y%m%d%H%M}", self.settings.per_minute, next_minute,
             next_minute + timedelta(hours=1)),
            (f"rate#{client}#d#{now:%Y%m%d}", self.settings.per_day, tomorrow,
             tomorrow + timedelta(days=1)),
        ], "questions")  # fmt: skip

    def count_feedback(self, client: str) -> None:
        """Count one feedback for this visitor (its own counter: rating answers never uses up
        questions), or refuse at the limit. Keeps a script from flooding the table."""
        now = self.clock()
        next_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        self._count([
            (f"rate#{client}#f#{now:%Y%m%d%H%M}", self.settings.feedback_per_minute, next_minute,
             next_minute + timedelta(hours=1)),
        ], "ratings")  # fmt: skip

    def _count(self, windows: list[tuple[str, int, datetime, datetime]], what: str) -> None:
        now = self.clock()
        for key, limit, resets_at, expires_at in windows:
            try:
                self.client.update_item(
                    TableName=self.table,
                    Key={"pk": {"S": key}},
                    # ADD creates the item at 0 if missing, then adds: create-or-increment.
                    UpdateExpression="ADD #count :one SET expires_at = :expires",
                    ConditionExpression="attribute_not_exists(#count) OR #count < :limit",
                    ExpressionAttributeNames={"#count": "count"},
                    ExpressionAttributeValues={
                        ":one": {"N": "1"},
                        ":limit": {"N": str(limit)},
                        ":expires": {"N": _epoch(expires_at)},
                    },
                )
            except self.client.exceptions.ConditionalCheckFailedException:
                wait = max(1, math.ceil((resets_at - now).total_seconds()))
                message = f"Too many {what}; try again in {wait} s."
                raise RequestError("rate_limited", 429, message, retry_after=wait) from None

    # --- after the turn --------------------------------------------------------------------
    def record_usage(self, usage: Usage) -> None:
        """Add the turn's cost to today's total (atomic, like the counters)."""
        now = self.clock()
        self.client.update_item(
            TableName=self.table,
            Key={"pk": {"S": f"spend#{now:%Y%m%d}"}},
            UpdateExpression="ADD usd_micros :cost SET expires_at = :expires",
            ExpressionAttributeValues={
                ":cost": {"N": str(self.settings.cost_usd_micros(usage))},
                ":expires": {"N": _epoch(now + timedelta(days=90))},
            },
        )


# --- off-topic lockout -------------------------------------------------------------------------


def _locked_out(retry_after: int, hours: int) -> RequestError:
    return RequestError(
        "locked_out",
        403,
        f"Chat is locked for {hours} hours after repeated off-topic questions.",
        retry_after=retry_after,
    )


class OffTopicStrikes(Protocol):
    """Where a visitor's off-topic strikes are kept. Blocking: the app runs these in a thread."""

    limit: int
    hours: int

    def check(self, client: str) -> int:
        """The visitor's strikes so far, or raises `RequestError` 403 locked_out at the limit."""
        ...

    def record(self, client: str) -> None:
        """Add one strike (the triage agent called the question off_topic)."""
        ...


class DynamoStrikes:
    """Strikes in the chat table (key ``strike#<client>``), one atomic UpdateItem per strike."""

    def __init__(
        self,
        table: str,
        settings: LimitSettings,
        *,
        client: Any | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.table = table
        self.limit = settings.off_topic_limit
        self.hours = settings.lockout_hours
        self.client = client or boto3.client("dynamodb")
        self.clock = clock or (lambda: datetime.now(UTC))

    def check(self, client: str) -> int:
        item = self.client.get_item(
            TableName=self.table, Key={"pk": {"S": f"strike#{client}"}}, ConsistentRead=True
        ).get("Item")
        if not item:
            return 0
        # TTL deletes expired items only eventually (up to days later): check the time too.
        expires = int(item["expires_at"]["N"])
        left = expires - int(self.clock().timestamp())
        if left <= 0:
            return 0
        strikes = int(item["count"]["N"])
        if strikes >= self.limit:
            raise _locked_out(left, self.hours)
        return strikes

    def record(self, client: str) -> None:
        expires = self.clock() + timedelta(hours=self.hours)
        # An expired item TTL hasn't deleted yet would carry its old count: start again at 1.
        try:
            self.client.update_item(
                TableName=self.table,
                Key={"pk": {"S": f"strike#{client}"}},
                UpdateExpression="ADD #count :one SET expires_at = :expires",
                ConditionExpression="attribute_not_exists(expires_at) OR expires_at > :now",
                ExpressionAttributeNames={"#count": "count"},
                ExpressionAttributeValues={
                    ":one": {"N": "1"},
                    ":expires": {"N": _epoch(expires)},
                    ":now": {"N": _epoch(self.clock())},
                },
            )
        except self.client.exceptions.ConditionalCheckFailedException:
            self.client.put_item(
                TableName=self.table,
                Item={
                    "pk": {"S": f"strike#{client}"},
                    "count": {"N": "1"},
                    "expires_at": {"N": _epoch(expires)},
                },
            )


class MemoryStrikes:
    """Strikes in this process's memory: for trying the lockout locally, where there's no
    DynamoDB (src/chat_local.py). Not used on Lambda.

    TODO(remove): local testing only. Delete once the lockout is settled, or once local runs
    use a real table (CHAT_TABLE); create_default_app is the only caller.
    """

    def __init__(self, settings: LimitSettings, clock: Callable[[], datetime] | None = None):
        self.limit = settings.off_topic_limit
        self.hours = settings.lockout_hours
        self.clock = clock or (lambda: datetime.now(UTC))
        self._strikes: dict[str, tuple[int, datetime]] = {}  # client -> (count, expires)

    def _current(self, client: str) -> tuple[int, datetime | None]:
        count, expires = self._strikes.get(client, (0, None))
        if expires is None or expires <= self.clock():
            return 0, None
        return count, expires

    def check(self, client: str) -> int:
        count, expires = self._current(client)
        if expires is not None and count >= self.limit:
            left = max(1, math.ceil((expires - self.clock()).total_seconds()))
            raise _locked_out(left, self.hours)
        return count

    def record(self, client: str) -> None:
        count, _ = self._current(client)
        self._strikes[client] = (count + 1, self.clock() + timedelta(hours=self.hours))
