"""When the model can't be used (credit gone, key rejected) the visitor sees a plain notice."""

import json

import anthropic
import httpx2 as httpx

from src.chat import events
from src.chat.harness import _error_event
from src.chat.llm import is_unavailable
from src.chat.telemetry import TurnSummary, emf_line


def _status_error(cls, status: int, message: str):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx.Response(status, request=request), body=None)


def test_credit_and_key_failures_are_unavailable_but_rate_limits_are_not():
    credit = _status_error(anthropic.BadRequestError, 400, "Your credit balance is too low")
    assert is_unavailable(credit)
    assert is_unavailable(_status_error(anthropic.AuthenticationError, 401, "invalid x-api-key"))
    assert not is_unavailable(_status_error(anthropic.BadRequestError, 400, "bad schema"))
    assert not is_unavailable(_status_error(anthropic.RateLimitError, 429, "slow down"))


def test_visitor_gets_a_plain_message_without_the_cause():
    error = events.CoreError("triage: credit balance is too low", events.UNAVAILABLE)
    body = _error_event(error)
    assert body.startswith("event: error\n")
    data = json.loads(body.split("data: ", 1)[1])
    assert data == {"code": "over_budget", "message": "The chat is currently unavailable."}


def test_unavailable_turn_sets_the_alarm_metric():
    summary = TurnSummary("m", "c", "v", "error", 5, error_code=events.UNAVAILABLE)
    assert json.loads(emf_line(summary, 0))["ModelUnavailable"] == 1
    summary = TurnSummary("m", "c", "v", "error", 5, error_code="upstream")
    assert json.loads(emf_line(summary, 0))["ModelUnavailable"] == 0
