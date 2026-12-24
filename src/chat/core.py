"""The seam between the back end and the AI: one turn in, a stream of events out.

The back end (harness, app, infrastructure) only knows this interface. The dummy core (backend
build plan, step 4.3) and later the real one (LLM loop, tools, prompts; design doc TODO 11)
implement it; swapping them changes nothing else.

Rules for an implementation:
- yield `events.Status` / `Delta` / `Tool` / `Focus` / `Suggestions`, then one `Finish`;
- never write SSE or HTTP, and never worry about unknown ids in links or focus: the harness
  makes them safe (contract 6.6 #3);
- raise `events.CoreError` for a model or upstream failure (anything else is `internal`);
- put cleanup (cancelling a model call) in ``finally``: when the visitor disconnects, the
  harness closes the generator and ``finally`` runs (contract 6.6 #7).
"""

import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from src.chat import events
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
class ChatTurn:
    client_request_id: str
    conversation_id: str
    message_id: str
    messages: tuple[ChatMessage, ...]  # oldest first, alternating, ends with the user's question
    context: ChatContext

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


class AnthropicCore:
    """The real core: a triage agent plans the retrieval, then an answer agent streams the
    reply. The plan's steps aren't executed yet (graph/sets unused): it shows in the debug
    panel only."""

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

        yield events.Status("Searching the graph for answers...")
        # TODO RAG step based on categorisation
        # Search

        # Answer section
        yield events.Status("Thinking...")
        async for event in self.answerer.answer(turn):
            if isinstance(event, events.Finish):  # the turn's usage: triage + answer
                event = replace(event, usage=add_usage(usage, event.usage))
            yield event
