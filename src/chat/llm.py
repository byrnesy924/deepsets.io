"""Calling Claude: the one place that talks to the Anthropic API.

An agent is a config (values in agents.py) plus two ways of calling the model:
- ``_stream``: free text, yielded as ``events.Delta``s and then one ``events.Finish``;
- ``_parse``: structured output, validated into a Pydantic model. Not streamed: a half-built
  object is no use to anyone.
Both turn API failures into ``events.CoreError``, which the harness reports as ``upstream``.
"""

import os
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, TypeVar

import anthropic
import pydantic
from anthropic import AsyncAnthropic
from anthropic.types import MessageParam
from dotenv import load_dotenv
from pydantic import BaseModel

from src.chat import events

Effort = Literal["low", "medium", "high", "xhigh", "max"]
T = TypeVar("T", bound=BaseModel)

_STOP: dict[str, events.StopReason] = {
    "end_turn": "end",
    "stop_sequence": "end",
    "max_tokens": "max_tokens",
    "refusal": "refused",
}


def api_key_from_ssm() -> str | None:
    """The key from the SSM SecureString named by ANTHROPIC_API_KEY_PARAM (Lambda), else None:
    then the SDK reads ANTHROPIC_API_KEY itself (local). The value is never in Terraform or code."""
    name = os.environ.get("ANTHROPIC_API_KEY_PARAM")
    if not name or os.environ.get("ANTHROPIC_API_KEY"):
        return None
    import boto3  # only on Lambda (the runtime provides it)

    response = boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)
    # Same defence as the origin secret: a BOM or whitespace never belongs in a key.
    return response["Parameter"]["Value"].lstrip(chr(0xFEFF)).strip()


@lru_cache(maxsize=1)
def get_client() -> AsyncAnthropic:
    """The Anthropic client, built on first use (not at import) and reused after.

    The key is ANTHROPIC_API_KEY (from .env locally, never committed) or, on Lambda, the SSM
    parameter ANTHROPIC_API_KEY_PARAM.
    """
    load_dotenv()
    return AsyncAnthropic(api_key=api_key_from_ssm())


@dataclass(frozen=True)
class AgentConfig:
    """An agent's prompt and hyperparameters."""

    name: str  # in logs and error messages
    model: str
    system: str
    max_tokens: int  # thinking counts against it too
    effort: Effort = "low"  # how hard the model thinks; the main cost/quality dial


def is_unavailable(exc: Exception) -> bool:
    """True when retrying won't help until the owner acts: the credit balance is used up (the API
    answers 400 "credit balance is too low"), or the key is rejected (401/403). Rate limits and
    overload (429/529) are not: they pass, so they stay `upstream` and the visitor can retry."""
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return True
    return isinstance(exc, anthropic.BadRequestError) and "credit balance" in str(exc).lower()


def usage_of(usage: Any) -> events.Usage:
    return events.Usage(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens)


def add_usage(a: events.Usage | None, b: events.Usage | None) -> events.Usage | None:
    """Usage summed over several calls (the spend cap needs the whole turn's tokens)."""
    if a is None or b is None:
        return a or b
    return events.Usage(a.input_tokens + b.input_tokens, a.output_tokens + b.output_tokens)


class Agent:
    """Base for every agent: holds its config and calls the model.

    A subclass adds one public method saying what the agent does (``TriageAgent.plan``,
    ``AnswerAgent.answer``) and builds it from ``_stream`` or ``_parse``.
    """

    def __init__(self, config: AgentConfig, client: AsyncAnthropic | None = None):
        self.config = config
        self._client = client  # None: the shared client (tests pass a fake)

    @property
    def client(self) -> AsyncAnthropic:
        return self._client or get_client()

    def _request(self, messages: Iterable[MessageParam], **overrides: Any) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "system": self.config.system,
            "messages": list(messages),
            "output_config": {"effort": self.config.effort},
            **overrides,
        }

    def _error(self, exc: Exception) -> events.CoreError:
        code = events.UNAVAILABLE if is_unavailable(exc) else "upstream"
        return events.CoreError(f"{self.config.name}: {exc}", code)

    async def _stream(
        self, messages: Iterable[MessageParam], **overrides: Any
    ) -> AsyncIterator[events.Delta | events.Finish]:
        """Text as it arrives, then a Finish with the stop reason and usage. Leaving the
        ``async with`` (also when the harness closes this generator) closes the HTTP stream."""
        try:
            async with self.client.messages.stream(**self._request(messages, **overrides)) as s:
                async for text in s.text_stream:
                    yield events.Delta(text)
                final = await s.get_final_message()
        except anthropic.APIError as exc:
            raise self._error(exc) from exc
        yield events.Finish(_STOP.get(final.stop_reason, "end"), usage_of(final.usage))

    async def _parse(
        self, messages: Iterable[MessageParam], schema: type[T], **overrides: Any
    ) -> tuple[T, events.Usage]:
        """A ``schema`` instance. Structured output constrains the model's decoding to the
        schema's JSON Schema, so the reply always parses (unless it is cut off or refused)."""
        try:
            response = await self.client.messages.parse(
                output_format=schema, **self._request(messages, **overrides)
            )
            parsed = response.parsed_output
        except anthropic.APIError as exc:
            raise self._error(exc) from exc
        except pydantic.ValidationError as exc:  # cut off mid-object (max_tokens)
            raise self._error(exc) from exc
        if parsed is None:
            raise self._error(ValueError(f"no {schema.__name__}: {response.stop_reason}"))
        return parsed, usage_of(response.usage)
