"""Per-visitor rate limits and the global daily spend cap (contract 6.4, 6.6 #8), in DynamoDB.

Table `deepsets-chat` (infra/chat), one key `pk`, items told apart by prefix:

    rate#<client>#m#<YYYYMMDDHHMM>   count       questions this minute     expires after 1 hour
    rate#<client>#d#<YYYYMMDD>       count       questions today           expires after 2 days
    rate#<client>#f#<YYYYMMDDHHMM>   count       feedback this minute      expires after 1 hour
    spend#<YYYYMMDD>                 usd_micros  model spend today (UTC)   expires after 90 days
    feedback#<messageId>             rating...   one per answer, replaced  expires after 1 year
                                                 on re-send (src/chat/feedback.py)

Every counter changes with ONE atomic UpdateItem (`ADD` + a condition), never read-then-write,
so two Lambdas serving the same visitor at once can't both slip under the limit.

<client> is HMAC-SHA256(origin secret, IP), cut to 16 hex characters: never the raw IP, and not
a plain hash (all IPv4 addresses can be hashed in minutes; an HMAC needs the key). IPv6 uses
the /64 prefix, since one person holds a whole /64.

**Changing the limits** (see docs/pipeline_map.md, section E): environment variables on the chat
Lambda, set in infra/chat (Terraform), defaults below:
    CHAT_RATE_PER_MINUTE=5  CHAT_RATE_PER_DAY=60  CHAT_DAILY_CAP_USD=1.00
    CHAT_PRICE_INPUT_PER_MTOK, CHAT_PRICE_OUTPUT_PER_MTOK  (the model's $ per million tokens)
"""

import hashlib
import hmac
import ipaddress
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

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
