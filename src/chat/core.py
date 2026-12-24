"""The seam between the back end and the AI: one turn in, a stream of events out.

The back end (harness, app, infrastructure) only knows this interface. The dummy core (backend
build plan, step 4.3) and later the real one (LLM loop, tools, prompts; design doc TODO 11)
implement it; swapping them changes nothing else.

Rules for an implementation:
- yield `events.Status` / `Delta` / `Tool` / `Focus` / `Suggestions`, then one `Finish`;
- yield `events.Triaged` once the question is classified (off-topic strikes count from it);
- never write SSE or HTTP, and never worry about unknown ids in links or focus: the harness
  makes them safe (contract 6.6 #3);
- raise `events.CoreError` for a model or upstream failure (anything else is `internal`);
- put cleanup (cancelling a model call) in ``finally``: when the visitor disconnects, the
  harness closes the generator and ``finally`` runs (contract 6.6 #7).
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from src.chat import events
from src.chat.agent_tools import AgentTools
from src.chat.events import CoreEvent
from src.chat.graph import ChatGraph
from src.chat.llm import add_usage
from src.chat.sets import SetLists

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class ChatContext:
    """What was on screen at Send (contract 6.1). A hint, not instructions; ids may be unknown."""

    graph_version: str | None = None
    selected_node: str | None = None
    island: int | None = None
    filter: dict | None = None
    path: dict | None = None


@dataclass(frozen=True)
class OffTopicStanding:
    """The visitor's off-topic strikes before this question (src/chat/limits.py). Set by the
    app, never from the request; None when the lockout is off."""

    strikes: int
    limit: int
    hours: int

    @property
    def remaining_after_this(self) -> int:
        """Off-topic questions still allowed if this one is off topic too."""
        return max(0, self.limit - self.strikes - 1)


@dataclass(frozen=True)
class ChatTurn:
    client_request_id: str
    conversation_id: str
    message_id: str
    messages: tuple[ChatMessage, ...]  # oldest first, alternating, ends with the user's question
    context: ChatContext
    off_topic: OffTopicStanding | None = None

    @property
    def question(self) -> str:
        return self.messages[-1].content


class ChatCore(Protocol):
    def answer(
        self, turn: ChatTurn, graph: ChatGraph, sets: SetLists | None = None
    ) -> AsyncIterator[CoreEvent]:
        """An async generator of events for one turn. ``sets`` (the sets and their tracklists)
        is None when the sets file isn't configured or couldn't be read: answer from the graph
        alone."""
        ...


MAX_STEPS = 5  # the triage prompt asks for at most 5; enforced here too


def _summarise(result: dict) -> str:
    """One line for the debug panel: the tool's note, else the size of its first list."""
    if note := result.get("note"):
        return str(note)
    for key, value in result.items():
        if isinstance(value, list):
            return f"{len(value)} {key}"
    return "ok"


class AnthropicCore:
    """The real core: a triage agent plans the retrieval, then an answer agent streams the
    reply from what the plan's steps looked up (agent_tools.py: plain lookups, no LLM)."""

    def __init__(self):
        from src.chat.agents import AnswerAgent, TriageAgent  # agents.py imports this module

        self.triage = TriageAgent()
        self.answerer = AnswerAgent()

    async def answer(
        self, turn: ChatTurn, graph: ChatGraph, sets: SetLists | None = None
    ) -> AsyncIterator[CoreEvent]:

        yield events.Status("Reading your question...")

        # Triage step - categorise query into global, entity, constrained, off_topic
        yield events.Tool(call_id="triage", name="triage", phase="start")
        started = time.perf_counter()
        plan, usage = await self.triage.plan(turn)
        steps_string = ", ".join(step.tool for step in plan.steps) or "none"
        # Consider not showing this step to the front end
        yield events.Tool(
            call_id="triage",
            name="triage",
            phase="end",
            ok=True,
            ms=round((time.perf_counter() - started) * 1000),
            summary=f"{plan.query_type}; steps: {steps_string}. {plan.rationale}",
        )
        log.info("triage plan: %s", plan.model_dump_json())
        yield events.Triaged(plan.query_type)  # the app counts off-topic strikes from this
        off_topic = turn.off_topic if plan.query_type == "off_topic" else None

        # Retrieval: run the plan's steps in order against the in-memory graph and sets
        facts: list[dict] = []
        if plan.steps:
            yield events.Status("Searching the graph for answers...")
            tools = AgentTools(graph, sets)
            for i, step in enumerate(plan.steps[:MAX_STEPS]):
                call_id = f"step-{i}"
                inputs = step.model_dump(exclude={"tool"})
                yield events.Tool(call_id=call_id, name=step.tool, phase="start", input=inputs)
                started = time.perf_counter()
                try:
                    result = await asyncio.to_thread(tools.run, step)  # first call builds indexes
                    ok, summary = True, _summarise(result)
                    facts.append({"tool": step.tool, "input": inputs, "result": result})
                except Exception:
                    log.exception("retrieval step %s failed", step.tool)
                    ok, summary = False, "failed"
                yield events.Tool(
                    call_id=call_id,
                    name=step.tool,
                    phase="end",
                    ok=ok,
                    ms=round((time.perf_counter() - started) * 1000),
                    summary=summary,
                )

        # Answer section
        yield events.Status("Thinking...")
        async for event in self.answerer.answer(turn, facts, off_topic=off_topic):
            if isinstance(event, events.Finish):  # the turn's usage: triage + answer
                event = replace(event, usage=add_usage(usage, event.usage))
            yield event
