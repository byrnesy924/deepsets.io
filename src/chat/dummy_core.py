import asyncio
from collections.abc import AsyncIterator

from src.chat import events
from src.chat.core import ChatTurn
from src.chat.graph import ChatGraph
from src.chat.sets import SetLists


class DummyCore:
    def __init__(self, pace: float = 0.7):

        self.pace = pace  # 0 in tests: no waiting

    async def answer(
        self, turn: ChatTurn, graph: ChatGraph, sets: SetLists | None = None
    ) -> AsyncIterator[events.CoreEvent]:
        """A dummy core that mimics what the LLM would do - a placeholder for the AI engineering"""

        yield events.Status("Thinking...")
        await asyncio.sleep(self.pace)

        yield events.Status("Selecting...")
        await asyncio.sleep(self.pace)

        # yield events.Tool(call_id="dummy", name="dummy", phase="start")

        yield events.Delta("I don't")
        await asyncio.sleep(self.pace)

        yield events.Delta(" know the answer to ")
        await asyncio.sleep(self.pace)

        yield events.Delta("that!")
        yield events.Suggestions(("Try again?", "This is another suggestion"))
        yield events.Finish(
            "end", events.Usage(input_tokens=42, output_tokens=42)
        )  # Dummy defaults
