"""Run and talk to the chat back end on this machine: the same app the Lambda runs.

    uv run python -m src.chat_local serve              # http://localhost:8000, reloads on save
    uv run python -m src.chat_local ask "Who is Ben UFO linked to?"
    uv run python -m src.chat_local ask                # a conversation: type, Enter; empty quits
    cd web; npm run dev -- --mode published            # the site, its chat proxied to :8000

Same as on Lambda: the app factory ``run.sh`` starts (``src.chat.app:create_default_app``), the
same environment variables, and the same data layout. The production stores are swapped for
their local mirrors, the ones ``--target local`` publishing writes:

    graph   map.deepsets.io/graph/v1/   ->  data/processed/publish/public/graph/v1/
    sets    s3://<private>/gold/chat/   ->  data/processed/publish/private/gold/chat/

Fill them with ``uv run python -m src.publish_graph publish`` and
``uv run python -m src.export_chat_sets``. ``--graph live`` reads the live site's graph instead.

Not like Lambda: no DynamoDB (rate limits, spend cap and feedback storage are off; set
CHAT_TABLE to use the real table; CHAT_OFF_TOPIC_LOCKOUT=on keeps off-topic strikes in memory
until the server restarts, e.g. with CHAT_OFF_TOPIC_LIMIT=1 to try it fast), no Lambda Web
Adapter in front (it only passes HTTP through), and your Python version:
``uv run --python 3.13 ...`` matches the runtime.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterable, Iterator

from src.utils.data_loading import PATHS

LOCAL_SECRET = "dev"  # web/vite.config.ts sends the same one
LOCAL_PUBLISH = PATHS.processed.dir / "publish"
LOCAL_GRAPH = LOCAL_PUBLISH / "public" / "graph" / "v1"
LOCAL_PRIVATE = LOCAL_PUBLISH / "private"
LIVE_GRAPH = "https://map.deepsets.io/graph/v1/"


def local_env(graph: str = "local", core: str | None = None) -> dict[str, str]:
    """The Lambda's chat variables, pointed at the local mirrors. Already-set ones win, except
    that an explicit ``core`` (the --core flag) beats an inherited CHAT_CORE."""
    if graph == "local":
        if not (LOCAL_GRAPH / "latest.json").exists():
            sys.exit(
                f"No local graph at {LOCAL_GRAPH}. Run `uv run python -m src.publish_graph "
                "publish`, or use --graph live."
            )
        graph_url = LOCAL_GRAPH.as_uri() + "/"
    else:
        graph_url = LIVE_GRAPH
    env = {
        "CHAT_ORIGIN_SECRET": LOCAL_SECRET,
        "CHAT_GRAPH_BASE_URL": graph_url,
        "CHAT_SETS_DIR": str(LOCAL_PRIVATE),
    }
    env = {k: os.environ.get(k, v) for k, v in env.items()}
    if core:
        env["CHAT_CORE"] = core
    return env


def serve(args: argparse.Namespace) -> None:
    import uvicorn

    env = local_env(args.graph, args.core)
    os.environ.update(env)  # inherited by the reload worker process too
    for key, value in sorted(env.items()):
        print(f"  {key}={'***' if 'SECRET' in key else value}")
    if not (LOCAL_PRIVATE / "gold").exists():
        print("  (no local sets yet: uv run python -m src.export_chat_sets)")
    uvicorn.run(
        "src.chat.app:create_default_app",
        factory=True,
        host="127.0.0.1",
        port=args.port,
        reload=args.reload,
        reload_dirs=[str(PATHS.root / "src")] if args.reload else None,
    )


def parse_sse(lines: Iterable[str]) -> Iterator[tuple[str, dict]]:
    """``(event, data)`` pairs from SSE text lines (contract 6.2); pings are skipped."""
    event, data = None, []
    for line in lines:
        line = line.rstrip("\r\n")
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif not line:
            if event and data:
                yield event, json.loads("\n".join(data))
            event, data = None, []


def _post(url: str, body: dict, secret: str) -> Iterator[str]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-Origin-Secret": secret},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=130) as response:  # the Lambda's timeout+
            for raw in response:
                yield raw.decode("utf-8")
    except urllib.error.HTTPError as err:  # refused before the stream (contract 6.4)
        yield from [
            "event: http_error",
            f"data: {json.dumps({'status': err.code, **json.load(err)})}",
            "",
        ]


def turn(args: argparse.Namespace, messages: list[dict], conversation: str | None):
    """One turn: print the stream as it arrives; return (answer text, conversation id)."""
    body = {
        "clientRequestId": f"local-{uuid.uuid4().hex[:8]}",
        "conversationId": conversation,
        "messages": messages,
        "context": {"graphVersion": None, "selectedNode": args.node, "island": args.island,
                    "filter": None, "path": None},
    }  # fmt: skip
    answer = []
    stream = _post(args.url.rstrip("/") + "/api/v1/chat", body, args.secret)
    for event, data in parse_sse(stream):
        if event == "delta":
            answer.append(data["text"])
            print(data["text"], end="", flush=True)
        elif event == "meta":
            conversation = data.get("conversationId") or conversation
            if args.verbose:
                print(f"[meta] {data}")
        elif event == "status":
            print(f"[{data['label']}]", flush=True)
        else:  # tool, focus, suggestions, done, error, http_error
            print(f"\n[{event}] {json.dumps(data, ensure_ascii=False)}", flush=True)
    return "".join(answer), conversation


def ask(args: argparse.Namespace) -> None:
    if args.question:
        turn(args, [{"role": "user", "content": args.question}], None)
        return
    messages: list[dict] = []
    conversation = None
    print("Ask the local chat (empty line quits).")
    while question := input("\nyou> ").strip():
        messages.append({"role": "user", "content": question})
        answer, conversation = turn(args, messages, conversation)
        messages.append({"role": "assistant", "content": answer or "(no answer)"})


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("serve", help="run the chat API on localhost")
    s.add_argument("--graph", choices=["local", "live"], default="local")
    s.add_argument("--core", help="module:Class of the chat core (default: CHAT_CORE or dummy)")
    s.add_argument("--port", type=int, default=8000)  # web/vite.config.ts proxies /api here
    s.add_argument("--no-reload", dest="reload", action="store_false",
                   help="one process, for the debugger (breakpoints)")  # fmt: skip
    s.set_defaults(func=serve)

    a = sub.add_parser("ask", help="send questions to a running chat API, print the stream")
    a.add_argument("question", nargs="?", help="omit for a back-and-forth conversation")
    a.add_argument("--node", help="the selected node, as if clicked on the map")
    a.add_argument("--island", type=int, help="the selected island (community)")
    a.add_argument("--url", default="http://localhost:8000")
    a.add_argument("--secret", default=os.environ.get("CHAT_ORIGIN_SECRET", LOCAL_SECRET))
    a.add_argument("-v", "--verbose", action="store_true", help="also print meta events")
    a.set_defaults(func=ask)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
