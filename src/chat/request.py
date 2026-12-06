"""Validate a chat request (contract 6.1; 6.6 #5, #6, #8) and turn it into a `ChatTurn`.

Strict on `messages` (the conversation the model will see: roles alternate, end with the user,
within limits), lenient on `context` (a hint about the screen: a field of the wrong type is
ignored, not an error). The back end is stateless, so this runs on every turn.
"""

import uuid
from dataclasses import dataclass

from src.chat.core import ChatContext, ChatMessage, ChatTurn

MAX_MESSAGES = 20
MAX_TOTAL_CHARS = 16_000  # the client trims to this; more means a client bug
MAX_QUESTION_CHARS = 2_000  # per user message: `too_long`
MAX_ID_CHARS = 100


@dataclass
class RequestError(Exception):
    """A request refused before streaming: HTTP status + `{"error": {code, message}}`."""

    code: str
    status: int
    message: str
    retry_after: int | None = None  # seconds; sent as Retry-After and retryAfterSeconds

    def body(self) -> dict:
        error = {"code": self.code, "message": self.message}
        if self.retry_after is not None:
            error["retryAfterSeconds"] = self.retry_after
        return {"error": error}


def _bad(message: str) -> RequestError:
    return RequestError("bad_request", 400, message)


def _id(value: object, name: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value or len(value) > MAX_ID_CHARS:
        raise _bad(f"{name} must be a string of 1-{MAX_ID_CHARS} characters")
    return value


def _messages(value: object) -> tuple[ChatMessage, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_MESSAGES:
        raise _bad(f"messages must be a list of 1-{MAX_MESSAGES} messages")
    messages = []
    for i, item in enumerate(value):
        expected = "user" if i % 2 == 0 else "assistant"
        if not isinstance(item, dict) or item.get("role") != expected:
            raise _bad("messages must alternate user / assistant, starting with user")
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            raise _bad("every message needs non-empty text content")
        if expected == "user" and len(content) > MAX_QUESTION_CHARS:
            raise RequestError(
                "too_long", 413, f"Messages are limited to {MAX_QUESTION_CHARS} characters."
            )
        messages.append(ChatMessage(expected, content))
    if messages[-1].role != "user":
        raise _bad("messages must end with the user's question")
    if sum(len(m.content) for m in messages) > MAX_TOTAL_CHARS:
        raise _bad(f"messages exceed {MAX_TOTAL_CHARS} characters in total")
    return tuple(messages)


def _optional(value: object, kind: type) -> object | None:
    return value if isinstance(value, kind) and not isinstance(value, bool) else None


def _context(value: object) -> ChatContext:
    if not isinstance(value, dict):
        return ChatContext()
    return ChatContext(
        graph_version=_optional(value.get("graphVersion"), str),
        selected_node=_optional(value.get("selectedNode"), str),
        island=_optional(value.get("island"), int),
        filter=_optional(value.get("filter"), dict),
        path=_optional(value.get("path"), dict),
    )


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def parse_turn(body: object, *, message_id: str | None = None) -> ChatTurn:
    """A validated turn, or raises `RequestError`. New ids: `c_…` (first turn), `m_…` (always)."""
    if not isinstance(body, dict):
        raise _bad("the body must be a JSON object")
    return ChatTurn(
        client_request_id=_id(body.get("clientRequestId"), "clientRequestId"),
        conversation_id=_id(body.get("conversationId"), "conversationId", nullable=True)
        or new_id("c"),
        message_id=message_id or new_id("m"),
        messages=_messages(body.get("messages")),
        context=_context(body.get("context")),
    )
