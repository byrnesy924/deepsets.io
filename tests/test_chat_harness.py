import asyncio
import json
import os
from pathlib import Path

import pytest

from src.chat.events import (
    CoreError,
    Delta,
    Finish,
    Focus,
    Status,
    Suggestions,
    Tool,
    Triaged,
    Usage,
)
from src.chat.harness import run_turn
from tests.chat_helpers import ScriptedCore, collect, events, make_turn, sample_graph

STREAMS = Path(__file__).parents[1] / "docs" / "contract" / "chat-streams"


def names(stream: str) -> list[str]:
    return [name for name, _ in events(stream)]


def test_meta_first_done_last_with_the_core_events_between():
    core = ScriptedCore(Status("Thinking…"), Delta("I don't know!"), Finish())
    stream = collect(core)
    assert names(stream) == ["meta", "status", "delta", "done"]
    meta = json.loads(events(stream)[0][1])
    assert meta == {"conversationId": "c_test", "messageId": "m_test",
                    "graphVersion": sample_graph().graph_version}  # fmt: skip


def test_a_core_that_ends_without_finish_still_gets_done():
    assert names(collect(ScriptedCore(Delta("hi"))))[-1] == "done"


def test_usage_is_reported_and_sent():
    seen = []
    stream = collect(ScriptedCore(Finish("end", Usage(10, 2))), on_usage=seen.append)
    assert seen == [Usage(10, 2)]
    assert json.loads(events(stream)[-1][1])["usage"] == {"inputTokens": 10, "outputTokens": 2}


def test_triage_goes_to_the_app_never_to_the_client():
    seen = []
    core = ScriptedCore(Triaged("off_topic"), Delta("hi"), Finish())
    stream = collect(core, on_triage=seen.append)
    assert seen == ["off_topic"]
    assert names(stream) == ["meta", "delta", "done"]
    assert names(collect(ScriptedCore(Triaged("global"), Finish()))) == ["meta", "done"]


def test_unknown_links_and_focus_ids_never_reach_the_client():
    core = ScriptedCore(
        Delta("[Ben UFO](node:Ben%20UFO) met [Nob"),
        Delta("ody](node:Nobody)."),
        Focus("f1", "nodes", ("Nobody",), "gone"),
        Focus("f2", "nodes", ("Ben UFO", "Nobody"), "kept"),
        Finish(),
    )
    stream = collect(core)
    deltas = "".join(json.loads(d)["text"] for n, d in events(stream) if n == "delta")
    assert deltas == "[Ben UFO](node:Ben%20UFO) met Nobody."
    focuses = [json.loads(d) for n, d in events(stream) if n == "focus"]
    assert [f["nodeIds"] for f in focuses] == [["Ben UFO"]]


def test_a_failing_core_ends_with_error_after_the_partial_answer():
    core = ScriptedCore(Delta("Partial "), fail=CoreError("model timed out"))
    stream = collect(core)
    assert names(stream) == ["meta", "delta", "error"]
    assert json.loads(events(stream)[-1][1])["code"] == "upstream"
    assert core.cleaned_up


def test_an_unexpected_exception_is_internal():
    stream = collect(ScriptedCore(fail=ValueError("bug")))
    assert json.loads(events(stream)[-1][1])["code"] == "internal"


def test_pings_while_the_core_is_quiet():
    core = ScriptedCore(Delta("slow"), Finish(), delay=0.05)
    stream = collect(core, ping_seconds=0.01)
    assert ": ping\n\n" in stream and names(stream)[-1] == "done"


def test_disconnecting_stops_the_core():
    core = ScriptedCore(Status("1"), Status("2"), Status("3"), Finish(), delay=0.05)

    async def leave_early():
        stream = run_turn(make_turn(), core, sample_graph())
        assert (await anext(stream)).startswith("event: meta")
        assert (await anext(stream)).startswith("event: status")
        await stream.aclose()  # what the server does when the visitor goes away

    asyncio.run(leave_early())
    assert core.cleaned_up


# --- Contract fixtures ---------------------------------------------------------------------
# Streams the harness produces, written to docs/contract/chat-streams/. The front end's tests
# run each one through its real SSE parser and event validator (web/src/chat/
# contractStreams.test.ts), so either side changing the event format breaks a test.
# Regenerate after an intended change:
#   UPDATE_CONTRACT_SAMPLE=1 uv run pytest tests/test_chat_harness.py

SCENARIOS = {
    "dummy-answer": ScriptedCore(
        Status("Thinking…"), Delta("I don't know!"), Finish("end", Usage(0, 0))
    ),  # fmt: skip
    "full-answer": ScriptedCore(
        Status("Looking up Ben UFO"),
        Tool("t1", "get_neighbours", "start", input={"id": "Ben UFO"}),
        Tool("t1", "get_neighbours", "end", ok=True, ms=12.5, summary="3 neighbours"),
        Delta("[Ben UFO](node:Ben%20UFO) is linked to "),
        Delta("[Joy Orbison](node:Joy%20Orbison) and [a ghost](node:Ghost)."),
        Focus("f1", "path", ("Ben UFO", "Joy Orbison"), "Ben UFO → Joy Orbison"),
        Focus("f2", "island", (), "Island 1", community_key=1),
        Suggestions(("Who else played with Ben UFO?", "Show island 1")),
        Finish("end", Usage(1200, 85)),
    ),
    "error-mid-answer": ScriptedCore(Delta("Partial answer "), fail=CoreError("timeout")),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_contract_stream_fixtures(name):
    stream = collect(SCENARIOS[name])
    path = STREAMS / f"{name}.sse"
    if os.environ.get("UPDATE_CONTRACT_SAMPLE") == "1":
        STREAMS.mkdir(parents=True, exist_ok=True)
        path.write_text(stream, encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == stream, (
        f"{path.name} differs from what the harness produces now: if the change is intended, "
        "regenerate with UPDATE_CONTRACT_SAMPLE=1 and run the web tests (npm test)"
    )
