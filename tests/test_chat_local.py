from src import chat_local
from src.chat_local import local_env, parse_sse


def test_parse_sse_yields_events_and_skips_pings():
    lines = [
        "event: meta\n", 'data: {"conversationId":"c1"}\n', "\n",
        ": ping\n", "\n",
        "event: delta\n", 'data: {"text":"Hi"}\n', "\n",
    ]  # fmt: skip
    assert list(parse_sse(lines)) == [("meta", {"conversationId": "c1"}), ("delta", {"text": "Hi"})]


def test_local_env_points_the_lambda_settings_at_the_local_mirrors(tmp_path, monkeypatch):
    graph = tmp_path / "public" / "graph" / "v1"
    graph.mkdir(parents=True)
    (graph / "latest.json").write_text("{}")
    monkeypatch.setattr(chat_local, "LOCAL_GRAPH", graph)
    monkeypatch.setattr(chat_local, "LOCAL_PRIVATE", tmp_path / "private")
    monkeypatch.delenv("CHAT_ORIGIN_SECRET", raising=False)
    monkeypatch.setenv("CHAT_SETS_DIR", "elsewhere")  # already set: kept
    monkeypatch.setenv("CHAT_CORE", "env.core:Core")

    env = local_env("local")
    url = env["CHAT_GRAPH_BASE_URL"]
    assert env["CHAT_ORIGIN_SECRET"] == "dev"
    assert url.startswith("file:///") and url.endswith("/")
    assert env["CHAT_SETS_DIR"] == "elsewhere"
    assert "CHAT_CORE" not in env  # the app reads the inherited one
    assert local_env("local", core="flag.core:Core")["CHAT_CORE"] == "flag.core:Core"  # flag wins
    assert local_env("live")["CHAT_GRAPH_BASE_URL"] == chat_local.LIVE_GRAPH
