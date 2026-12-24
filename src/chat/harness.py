"""Run one chat turn: the core's events in, a contract-shaped SSE stream out (contract 6.2, 6.6).

    meta ─► status / tool / delta / focus / suggestions (core's order, made safe) ─► done | error

What the harness guarantees, whatever the core does:
- `meta` is sent before the core does any work (6.6 #1: within ~2 s);
- every link and focus names an id that exists in this graph version (6.6 #3, via LinkGuard);
- a `: ping` goes out whenever nothing else has for `ping_seconds` (6.6 #1);
- exactly one closing `done` or `error`, even when the core fails mid-answer (6.6 #2); the
  answer so far is sent first, so it stays visible;
- when the visitor disconnects, the core's generator is closed, so its ``finally`` can stop the
  model call (6.6 #7).
"""

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from src.chat.core import ChatCore, ChatTurn
from src.chat.events import (
    PING,
    UNAVAILABLE,
    CoreError,
    Delta,
    Finish,
    Focus,
    Triaged,
    Usage,
    sse,
    to_wire,
)
from src.chat.graph import ChatGraph
from src.chat.links import LinkGuard, clean_focus
from src.chat.sets import SetLists
from src.chat.telemetry import TurnSummary

log = logging.getLogger(__name__)

PING_SECONDS = 15.0


@dataclass(frozen=True)
class _Ended:  # the core's generator finished without a Finish
    pass


@dataclass(frozen=True)
class _Failed:
    error: BaseException


def _error_event(error: BaseException) -> str:
    if isinstance(error, CoreError) and error.code == UNAVAILABLE:
        # No detail: the cause (credit, key) is for the owner's logs and alarm, not the visitor.
        return sse("error", {"code": UNAVAILABLE, "message": "The chat is currently unavailable."})
    if isinstance(error, CoreError):
        code, message = error.code, "The model didn't answer."
    else:
        code, message = "internal", "Something went wrong."
    return sse("error", {"code": code, "message": message + str(error)})


async def run_turn(
    turn: ChatTurn,
    core: ChatCore,
    graph: ChatGraph,
    *,
    sets: SetLists | None = None,
    ping_seconds: float = PING_SECONDS,
    on_usage: Callable[[Usage], None | Awaitable[None]] | None = None,
    on_triage: Callable[[str], None | Awaitable[None]] | None = None,
    on_turn: Callable[[TurnSummary], None] | None = None,
) -> AsyncIterator[str]:
    """The SSE text of one turn, event by event. ``on_triage`` gets the triage agent's
    query_type (never sent to the client). ``on_turn`` gets a summary when the turn ends,
    however it ends (done, error, or the visitor leaving): the per-turn log line (5.1)."""
    started = time.monotonic()
    summary: dict = {"outcome": "cancelled"}  # until proven otherwise

    # The core runs as its own task feeding a queue, so this loop can send pings while the
    # core waits (on the model, a tool...) and can cancel it when the visitor leaves.
    queue: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:
        events = core.answer(turn, graph, sets)
        try:
            async for event in events:
                await queue.put(event)
            await queue.put(_Ended())
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - reported to the client as `error`
            await queue.put(_Failed(error))
        finally:
            await events.aclose()  # runs the core's ``finally`` (stop the model call)

    # Started before `meta` is sent (so a visitor leaving at any point, even right after `meta`,
    # lands in ``finally`` below); its events are only read after `meta`, which stays first.
    task = asyncio.create_task(pump())
    guard = LinkGuard(graph)
    try:
        yield sse("meta", {
            "conversationId": turn.conversation_id,
            "messageId": turn.message_id,
            "graphVersion": graph.graph_version,
        })  # fmt: skip
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), ping_seconds)
            except TimeoutError:
                yield PING
                continue

            if isinstance(item, Triaged):
                if on_triage is not None:  # awaited now: Lambda may freeze after the response
                    recorded = on_triage(item.query_type)
                    if inspect.isawaitable(recorded):
                        await recorded
            elif isinstance(item, Delta):
                if text := guard.feed(item.text):
                    yield sse("delta", {"text": text})
            elif isinstance(item, Focus):
                if focus := clean_focus(item, graph):
                    yield sse(*to_wire(focus))
            elif isinstance(item, (Finish, _Ended, _Failed)):
                if rest := guard.flush():
                    yield sse("delta", {"text": rest})
                if isinstance(item, _Failed):
                    log.error("chat core failed", exc_info=item.error)
                    error = item.error
                    code = error.code if isinstance(error, CoreError) else "internal"
                    summary.update(outcome="error", error_code=code)
                    yield _error_event(item.error)
                    return
                finish = item if isinstance(item, Finish) else Finish()
                summary.update(outcome="done", stop_reason=finish.stop_reason, usage=finish.usage)
                if finish.usage is not None and on_usage is not None:
                    # Awaited before `done`: after the response ends, Lambda may freeze the
                    # process, so a spend record left running in the background could be lost.
                    recorded = on_usage(finish.usage)
                    if inspect.isawaitable(recorded):
                        await recorded
                yield sse(*to_wire(finish))
                return
            else:  # Status, Tool, Suggestions
                yield sse(*to_wire(item))
    except (GeneratorExit, asyncio.CancelledError):
        # The server closed this stream before `done`: the visitor disconnected.
        log.info("turn %s cancelled by the client; stopping the core", turn.message_id)
        raise
    finally:
        # Normal end, or the visitor disconnected (this generator was closed or cancelled).
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if on_turn is not None:
            turn_summary = TurnSummary(
                message_id=turn.message_id,
                conversation_id=turn.conversation_id,
                graph_version=graph.graph_version,
                duration_ms=round((time.monotonic() - started) * 1000),
                **summary,
            )
            try:
                on_turn(turn_summary)
            except Exception:  # a logging problem must never break a turn
                log.exception("couldn't report the turn")
