"""Shared by the chat tests: the golden sample graph, and running a turn to plain SSE text."""

import asyncio
from pathlib import Path

from src.chat.core import ChatContext, ChatMessage, ChatTurn
from src.chat.graph import ChatGraph
from src.chat.harness import run_turn
from src.graph_contract import load_graph

SAMPLE = Path(__file__).parents[1] / "docs" / "contract" / "graph.v1.sample.json"


def sample_graph() -> ChatGraph:
    return ChatGraph.from_payload(load_graph(SAMPLE.read_bytes()))


def make_turn(question: str = "Who is Ben UFO?") -> ChatTurn:
    return ChatTurn(
        client_request_id="req-1",
        conversation_id="c_test",
        message_id="m_test",
        messages=(ChatMessage("user", question),),
        context=ChatContext(),
    )


def collect(core, graph=None, **kwargs) -> str:
    """Run one turn to completion and return the whole stream as text."""

    async def run() -> str:
        parts = [
            part async for part in run_turn(make_turn(), core, graph or sample_graph(), **kwargs)
        ]
        return "".join(parts)

    return asyncio.run(run())


def events(stream: str) -> list[tuple[str, str]]:
    """(event, data) pairs, pings dropped: enough to check order and content."""
    pairs = []
    for block in stream.split("\n\n"):
        lines = [line for line in block.splitlines() if not line.startswith(":")]
        if lines:
            fields = dict(line.split(": ", 1) for line in lines)
            pairs.append((fields["event"], fields["data"]))
    return pairs


class ScriptedCore:
    """A core that yields a fixed list of events (and records whether its cleanup ran)."""

    def __init__(self, *script, delay: float = 0.0, fail: Exception | None = None):
        self.script = script
        self.delay = delay
        self.fail = fail
        self.cleaned_up = False

    async def answer(self, turn, graph, sets=None):
        try:
            for event in self.script:
                if self.delay:
                    await asyncio.sleep(self.delay)
                yield event
            if self.fail:
                raise self.fail
        finally:
            self.cleaned_up = True
