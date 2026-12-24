import json

import pytest
from fastapi.testclient import TestClient

from src.chat.app import MAX_BODY_BYTES, create_app
from src.chat.events import Delta, Finish, Status, Triaged, Usage
from src.chat.limits import LimitSettings, MemoryStrikes, client_key
from src.chat.request import RequestError
from tests.chat_helpers import ScriptedCore, events, sample_graph

SECRET = "test-secret"


class StaticGraphs:
    def __init__(self, graph=None, error=None):
        self.graph, self.error = graph or sample_graph(), error

    def get(self):
        if self.error:
            raise self.error
        return self.graph


def client(graphs=None) -> TestClient:
    core = ScriptedCore(Status("Thinking…"), Delta("I don't know!"), Finish())
    return TestClient(create_app(core, graphs or StaticGraphs(), origin_secret=SECRET))


def post(c, body, secret=SECRET, raw=None):
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        headers["X-Origin-Secret"] = secret
    return c.post(
        "/api/v1/chat", content=raw if raw is not None else json.dumps(body), headers=headers
    )


BODY = {
    "clientRequestId": "r1",
    "conversationId": None,
    "messages": [{"role": "user", "content": "hi"}],
    "context": {},
}


def test_streams_a_turn():
    response = post(client(), BODY)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert [n for n, _ in events(response.text)] == ["meta", "status", "delta", "done"]


@pytest.mark.parametrize("secret", [None, "", "wrong"])
def test_requests_without_the_worker_secret_are_forbidden(secret):
    response = post(client(), BODY, secret=secret)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "bad_request"


def test_error_bodies_follow_the_contract():
    c = client()
    assert post(c, None, raw="{not json").json() == {
        "error": {"code": "bad_request", "message": "The body is not valid JSON."}
    }
    too_long = BODY | {"messages": [{"role": "user", "content": "x" * 2001}]}
    assert (post(c, too_long).status_code, post(c, too_long).json()["error"]["code"]) == (
        413,
        "too_long",
    )
    assert post(c, None, raw="x" * (MAX_BODY_BYTES + 1)).status_code == 413


def test_no_graph_is_upstream():
    response = post(client(StaticGraphs(error=OSError("down"))), BODY)
    assert (response.status_code, response.json()["error"]["code"]) == (502, "upstream")


def test_only_post_is_allowed():
    assert client().get("/api/v1/chat").status_code == 405


class FakeLimits:
    """Records what the app asks of the limits; can be told to refuse."""

    def __init__(self, refuse: RequestError | None = None):
        self.refuse = refuse
        self.settings = LimitSettings()  # the app prices each turn's log line with these
        self.clients, self.recorded = [], []

    def check_budget(self):
        if self.refuse and self.refuse.code == "over_budget":
            raise self.refuse

    def count_question(self, client):
        self.clients.append(client)
        if self.refuse and self.refuse.code == "rate_limited":
            raise self.refuse

    def record_usage(self, usage):
        self.recorded.append(usage)


def limited_client(limits) -> TestClient:
    core = ScriptedCore(Delta("hi"), Finish("end", Usage(42, 42)))
    return TestClient(create_app(core, StaticGraphs(), origin_secret=SECRET, limits=limits))


def test_limits_count_the_worker_supplied_client_and_record_spend():
    limits = FakeLimits()
    c = limited_client(limits)
    c.post("/api/v1/chat", json=BODY, headers={"X-Origin-Secret": SECRET, "X-Client-IP": "1.2.3.4"})
    assert limits.clients == [client_key("1.2.3.4", SECRET)]
    assert limits.recorded == [Usage(42, 42)]


def test_rate_limited_has_retry_after():
    refusal = RequestError("rate_limited", 429, "Too many questions.", retry_after=30)
    response = post(limited_client(FakeLimits(refusal)), BODY)
    assert (response.status_code, response.headers["retry-after"]) == (429, "30")
    assert response.json()["error"]["retryAfterSeconds"] == 30


def test_over_budget_is_503():
    refusal = RequestError("over_budget", 503, "Chat is resting for today.")
    response = post(limited_client(FakeLimits(refusal)), BODY)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "over_budget")


def test_each_turn_prints_one_emf_line(capsys):
    post(limited_client(FakeLimits()), BODY)
    lines = [line for line in capsys.readouterr().out.splitlines() if '"chat_turn"' in line]
    [record] = [json.loads(line) for line in lines]
    assert (record["outcome"], record["inputTokens"], record["CostMicros"]) == ("done", 42, 26)


def test_an_empty_secret_is_refused_at_startup():
    with pytest.raises(ValueError):
        create_app(ScriptedCore(), StaticGraphs(), origin_secret="")


class TriagedCore:
    """Classifies every question as ``query_type`` and keeps the standing each turn got."""

    def __init__(self, query_type):
        self.query_type, self.standings = query_type, []

    async def answer(self, turn, graph, sets=None):
        self.standings.append(turn.off_topic)
        yield Triaged(self.query_type)
        yield Finish()


def strikes_client(core, strikes=None, limits=None) -> TestClient:
    return TestClient(create_app(core, StaticGraphs(), origin_secret=SECRET, limits=limits,
                                 strikes=strikes))  # fmt: skip


def test_three_off_topic_questions_lock_the_visitor_out():
    core, limits = TriagedCore("off_topic"), FakeLimits()
    c = strikes_client(core, MemoryStrikes(LimitSettings()), limits)
    for _ in range(3):
        assert post(c, BODY).status_code == 200
    assert [s.remaining_after_this for s in core.standings] == [2, 1, 0]  # the warning's count

    response = post(c, BODY)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "locked_out")
    assert response.headers["retry-after"] == str(24 * 3600)
    assert len(limits.clients) == 3  # a locked-out visitor's refusals use up no questions


def test_on_topic_questions_are_not_strikes_and_do_not_reset_them():
    strikes = MemoryStrikes(LimitSettings())
    off, on = (
        strikes_client(TriagedCore("off_topic"), strikes),
        strikes_client(TriagedCore("entity"), strikes),
    )
    post(off, BODY)
    post(on, BODY)
    post(off, BODY)
    assert strikes.check(client_key("testclient", SECRET)) == 2


def test_lockout_off_means_no_standing_and_no_lockout():
    core = TriagedCore("off_topic")
    c = strikes_client(core)
    assert all(post(c, BODY).status_code == 200 for _ in range(4))
    assert core.standings == [None] * 4
