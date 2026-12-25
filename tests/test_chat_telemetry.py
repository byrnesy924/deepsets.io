import asyncio
import json

from src.chat.events import CoreError, Delta, Finish, Status, Usage
from src.chat.harness import run_turn
from src.chat.telemetry import NAMESPACE, TurnSummary, emf_line
from tests.chat_helpers import ScriptedCore, collect, make_turn, sample_graph


def summaries(core) -> list[TurnSummary]:
    seen = []
    collect(core, on_turn=seen.append)
    return seen


def test_a_finished_turn_is_reported_once_with_its_usage():
    [summary] = summaries(ScriptedCore(Delta("hi"), Finish("end", Usage(42, 7))))
    assert (summary.outcome, summary.stop_reason, summary.usage) == ("done", "end", Usage(42, 7))
    assert summary.message_id == "m_test" and summary.duration_ms >= 0


def test_a_failed_turn_is_reported_with_its_error_code():
    [summary] = summaries(ScriptedCore(Delta("partial"), fail=CoreError("timeout")))
    assert (summary.outcome, summary.error_code, summary.usage) == ("error", "upstream", None)


def test_a_turn_the_visitor_left_is_reported_as_cancelled():
    seen = []
    core = ScriptedCore(Status("1"), Status("2"), Finish(), delay=0.05)

    async def leave_early():
        stream = run_turn(make_turn(), core, sample_graph(), on_turn=seen.append)
        await anext(stream)  # meta
        await stream.aclose()

    asyncio.run(leave_early())
    assert [s.outcome for s in seen] == ["cancelled"]


def test_a_broken_reporter_never_breaks_the_turn():
    def explode(summary):
        raise RuntimeError("logging is down")

    stream = collect(ScriptedCore(Finish()), on_turn=explode)
    assert "event: done" in stream


def test_emf_line_shape():
    summary = TurnSummary("m_1", "c_1", "v1", "done", 812, stop_reason="end", usage=Usage(42, 42))
    record = json.loads(emf_line(summary, cost_micros=26, now_ms=1_700_000_000_000))

    [metrics] = record["_aws"]["CloudWatchMetrics"]
    assert metrics["Namespace"] == NAMESPACE
    assert {m["Name"] for m in metrics["Metrics"]} == {
        "Turns",
        "FailedTurns",
        "ModelUnavailable",
        "CostMicros",
    }
    # Every metric named in _aws must be a top-level number in the same record (EMF's rule).
    assert (record["Turns"], record["FailedTurns"], record["CostMicros"]) == (1, 0, 26)
    assert record["messageId"] == "m_1" and record["durationMs"] == 812
    # Deliberately absent: what was asked or answered, and who asked.
    assert not {"question", "answer", "client", "ip"} & set(record)


def test_emf_line_is_one_line_and_counts_a_failure():
    summary = TurnSummary("m_1", "c_1", "v1", "error", 5, error_code="internal")
    line = emf_line(summary, 0)
    assert "\n" not in line and json.loads(line)["FailedTurns"] == 1
