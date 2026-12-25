"""One log line per chat turn (backend build plan 5.1): for debugging, and as metrics.

The line is JSON in CloudWatch's Embedded Metric Format (EMF): CloudWatch reads the `_aws`
block and turns the named fields into metrics, with no extra API calls and no SDK:

    Deepsets/Chat  Turns        one per finished turn (done, error or cancelled)
                   FailedTurns  1 if the turn ended in an `error` event (the 5.3 failure alarm)
                   CostMicros   that turn's model cost in micro-dollars (the 5.3 spend alarm)

What it deliberately leaves out: the question, the answer and the visitor (not even hashed).
It answers "what happened to turn m_…?" for 14 days (the log group's retention), not "what do
people ask?" (per-answer analytics were declined 2026-12-06; feedback items hold rated text).

Query it in CloudWatch Logs Insights (docs/pipeline_map.md, section F), e.g.
    filter event = "chat_turn" | stats sum(Turns), sum(CostMicros)/1e6 as usd by bin(1d)
"""

import json
import sys
import time
from dataclasses import dataclass
from typing import Literal

from src.chat.events import UNAVAILABLE, Usage

NAMESPACE = "Deepsets/Chat"
Outcome = Literal["done", "error", "cancelled"]


@dataclass(frozen=True)
class TurnSummary:
    message_id: str
    conversation_id: str
    graph_version: str
    outcome: Outcome
    duration_ms: int
    stop_reason: str | None = None  # done only: end / max_tokens / refused
    error_code: str | None = None  # error only: upstream / internal
    usage: Usage | None = None


def emf_line(summary: TurnSummary, cost_micros: int, now_ms: int | None = None) -> str:
    """The turn as one line of EMF JSON."""
    record = {
        "_aws": {
            "Timestamp": now_ms if now_ms is not None else int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [[]],  # one series per metric: no per-turn dimensions (cost)
                    "Metrics": [
                        {"Name": "Turns", "Unit": "Count"},
                        {"Name": "FailedTurns", "Unit": "Count"},
                        {"Name": "ModelUnavailable", "Unit": "Count"},
                        {"Name": "CostMicros", "Unit": "None"},
                    ],
                }
            ],
        },
        "Turns": 1,
        # Turns that ended in an `error` event. Lambda's own Errors metric can't see these: the
        # app answers them gracefully, so the invocation itself succeeds.
        "FailedTurns": 1 if summary.outcome == "error" else 0,
        # The model can't be used until the owner acts (credit gone, key rejected): alarm at once.
        "ModelUnavailable": 1 if summary.error_code == UNAVAILABLE else 0,
        "CostMicros": cost_micros,
        "event": "chat_turn",
        "messageId": summary.message_id,
        "conversationId": summary.conversation_id,
        "graphVersion": summary.graph_version,
        "outcome": summary.outcome,
        "stopReason": summary.stop_reason,
        "errorCode": summary.error_code,
        "inputTokens": summary.usage.input_tokens if summary.usage else 0,
        "outputTokens": summary.usage.output_tokens if summary.usage else 0,
        "durationMs": summary.duration_ms,
    }
    return json.dumps(record, separators=(",", ":"))


def print_turn(summary: TurnSummary, cost_micros: int) -> None:
    """Straight to stdout, not through `logging`: CloudWatch only reads EMF from a line that is
    the bare JSON, and the logging format would put "INFO:..." in front of it."""
    print(emf_line(summary, cost_micros), file=sys.stdout, flush=True)
