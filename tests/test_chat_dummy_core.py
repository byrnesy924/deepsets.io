import json

from src.chat.dummy_core import DummyCore
from tests.chat_helpers import collect, events


def test_dummy_core():
    stream = events(collect(core=DummyCore(pace=0.000001)))

    names = [name for name, _ in stream]
    data = [json.loads(d) for _, d in stream]  # the same events, data as dicts

    meta = data[0]

    pairs = list(zip(stream, data, strict=True))
    answer_text = "".join(d["text"] for (name, _), d in pairs if name == "delta")
    suggestions = next(d["items"] for (name, _), d in pairs if name == "suggestions")
    done = data[-1]

    assert names == ["meta", "status", "status", "delta", "delta", "delta", "suggestions", "done"]
    assert set(meta) == {"conversationId", "messageId", "graphVersion"}
    assert answer_text == "I don't know the answer to that!"
    assert suggestions == ["Try again?", "This is another suggestion"]
    assert done == {"stopReason": "end", "usage": {"inputTokens": 42, "outputTokens": 42}}
