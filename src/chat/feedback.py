"""Thumbs up / down on an answer (contract 6.5): validate, then keep one item per answer.

    POST /api/v1/chat/feedback
    {conversationId, messageId, rating: "up"|"down", comment?, question, answer}  ->  204

Nothing is stored during the chat itself, so the client sends the question and the answer with
the rating. One item per `messageId`, written with PutItem, which replaces: rating an answer
again (changing your mind) overwrites, so the endpoint is idempotent.

Reading it back later (e.g. to review answers rated "down"): items `feedback#<messageId>` in the
`deepsets-chat` table, kept a year.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3

from src.chat.request import MAX_ID_CHARS, MAX_QUESTION_CHARS, RequestError

MAX_COMMENT_CHARS = 500
MAX_ANSWER_CHARS = 20_000
KEEP_FOR = timedelta(days=365)


@dataclass(frozen=True)
class Feedback:
    conversation_id: str
    message_id: str
    rating: str  # "up" | "down"
    question: str
    answer: str
    comment: str | None = None


def _bad(message: str) -> RequestError:
    return RequestError("bad_request", 400, message)


def _text(body: dict, name: str, limit: int, *, required: bool = True) -> str | None:
    value = body.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise _bad(f"{name} must be a non-empty string")
    if len(value) > limit:
        raise RequestError("too_long", 413, f"{name} is limited to {limit} characters.")
    return value


def parse_feedback(body: object) -> Feedback:
    if not isinstance(body, dict):
        raise _bad("the body must be a JSON object")
    if body.get("rating") not in ("up", "down"):
        raise _bad('rating must be "up" or "down"')
    return Feedback(
        conversation_id=_text(body, "conversationId", MAX_ID_CHARS),
        message_id=_text(body, "messageId", MAX_ID_CHARS),
        rating=body["rating"],
        question=_text(body, "question", MAX_QUESTION_CHARS),
        answer=_text(body, "answer", MAX_ANSWER_CHARS),
        comment=_text(body, "comment", MAX_COMMENT_CHARS, required=False),
    )


class DynamoFeedback:
    def __init__(
        self,
        table: str,
        *,
        client: Any | None = None,  # a boto3 DynamoDB client (tests pass a fake)
        clock: Callable[[], datetime] | None = None,  # returns "now" (tests pass a fixed time)
    ):
        self.table = table
        self.client = client or boto3.client("dynamodb")
        self.clock = clock or (lambda: datetime.now(UTC))

    def save(self, feedback: Feedback, client_key: str) -> None:
        """One item per answer; a re-send replaces it (PutItem overwrites)."""
        now = self.clock()
        item = {
            "pk": {"S": f"feedback#{feedback.message_id}"},
            "conversation_id": {"S": feedback.conversation_id},
            "rating": {"S": feedback.rating},
            "question": {"S": feedback.question},
            "answer": {"S": feedback.answer},
            "client": {"S": client_key},  # the hashed visitor, never the IP
            "created_at": {"S": now.isoformat(timespec="seconds")},
            "expires_at": {"N": str(int((now + KEEP_FOR).timestamp()))},
        }
        if feedback.comment:
            item["comment"] = {"S": feedback.comment}
        self.client.put_item(TableName=self.table, Item=item)
