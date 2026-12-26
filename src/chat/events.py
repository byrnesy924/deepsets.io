"""What a chat core yields, and how the harness writes it as Server-Sent Events (contract 6.2).

A core yields these plain objects; it never formats SSE or touches HTTP. The harness adds `meta`
and the closing `done` / `error`, makes links and focus ids safe, and sends keep-alive pings.
"""

import json
from dataclasses import dataclass
from typing import Any, Literal

StopReason = Literal["end", "max_tokens", "refused"]


@dataclass(frozen=True)
class Status:
    """A progress line under the question, e.g. "Finding a path between A and B"."""

    label: str


@dataclass(frozen=True)
class Delta:
    """More answer text (Markdown subset, contract 6.6 #4). May split anywhere, even mid-link."""

    text: str


@dataclass(frozen=True)
class Tool:
    """A tool call starting or ending (debug panel only, contract 6.6 #10)."""

    call_id: str
    name: str
    phase: Literal["start", "end"]
    input: Any = None
    ok: bool | None = None
    ms: float | None = None
    summary: str | None = None


@dataclass(frozen=True)
class Focus:
    """A "Show on map" chip. For kind "path", node_ids are in walking order."""

    focus_id: str
    kind: Literal["nodes", "path", "island"]
    node_ids: tuple[str, ...]
    label: str
    community_key: int | str | None = None


@dataclass(frozen=True)
class Suggestions:
    """Up to three follow-up questions."""

    items: tuple[str, ...]


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Finish:
    """The core is done. ``usage`` feeds the daily spend cap and the `done` event."""

    stop_reason: StopReason = "end"
    usage: Usage | None = None


@dataclass(frozen=True)
class Triaged:
    """How the triage agent classified the question. Internal: the harness hands it to the app
    (off-topic strikes) and never sends it to the client."""

    query_type: str


CoreEvent = Status | Delta | Tool | Focus | Suggestions | Triaged | Finish


# The model can't be used until the owner acts: credit used up, or the key rejected. The contract
# has no "chat is down" code, so this reuses `over_budget` ("chat is resting"): the front end
# already shows it without a Retry button. TODO: a dedicated `unavailable` code (contract change).
UNAVAILABLE = "over_budget"


class CoreError(Exception):
    """A core failure with a contract error code; any other exception becomes `internal`."""

    def __init__(
        self,
        message: str,
        code: Literal["upstream", "internal", "over_budget"] = "upstream",
    ):
        super().__init__(message)
        self.code = code


PING = ": ping\n\n"  # an SSE comment: keeps proxies from closing a quiet stream


def sse(event: str, data: dict) -> str:
    """One SSE event. ``json.dumps`` escapes newlines, so `data` is always one line."""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {body}\n\n"


def to_wire(event: CoreEvent) -> tuple[str, dict]:
    """The contract's event name and `data` (camelCase, optional fields left out)."""
    match event:
        case Status(label):
            return "status", {"label": label}
        case Delta(text):
            return "delta", {"text": text}
        case Tool():
            data = {"callId": event.call_id, "name": event.name, "phase": event.phase}
            for key, value in (("input", event.input), ("ok", event.ok), ("ms", event.ms),
                               ("summary", event.summary)):  # fmt: skip
                if value is not None:
                    data[key] = value
            return "tool", data
        case Focus():
            data = {
                "focusId": event.focus_id,
                "kind": event.kind,
                "nodeIds": list(event.node_ids),
                "label": event.label,
            }
            if event.community_key is not None:
                data["communityKey"] = event.community_key
            return "focus", data
        case Suggestions(items):
            return "suggestions", {"items": list(items)[:3]}
        case Finish(stop_reason, usage):
            data = {"stopReason": stop_reason}
            if usage is not None:
                data["usage"] = {
                    "inputTokens": usage.input_tokens,
                    "outputTokens": usage.output_tokens,
                }
            return "done", data
    raise TypeError(f"not a core event: {event!r}")
