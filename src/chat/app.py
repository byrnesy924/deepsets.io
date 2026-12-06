"""The chat API (contract 6.1-6.4): FastAPI, run on AWS Lambda by the Lambda Web Adapter.

    POST /api/v1/chat           one turn, streamed as SSE
    POST /api/v1/chat/feedback  (backend build plan step 4.11)

Only the site's Cloudflare Worker may call it: the Worker adds the shared secret header
(`X-Origin-Secret`); anything else gets 403 (contract 6.6 #9). Checks that refuse a turn
(secret, size, shape) run before the stream starts, so they come back as an HTTP status with
`{"error": {code, message}}` (contract 6.4).

Local run (a graph from the live site, the dummy core, secret "dev"):

    $env:CHAT_ORIGIN_SECRET = "dev"
    uv run uvicorn src.chat.app:create_default_app --factory --port 8000
    # in a second terminal: a one-question turn (body in tests/fixtures/chat_request.json)
    curl.exe -N -H "X-Origin-Secret: dev" -H "Content-Type: application/json" `
      --data "@tests/fixtures/chat_request.json" http://localhost:8000/api/v1/chat
"""

import asyncio
import importlib
import json
import logging
import os
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from src.chat.core import ChatCore
from src.chat.events import Usage
from src.chat.graph import DEFAULT_BASE_URL, GraphLoader
from src.chat.harness import PING_SECONDS, run_turn
from src.chat.limits import DynamoLimits, LimitSettings, client_key
from src.chat.request import RequestError, parse_turn

log = logging.getLogger(__name__)

SECRET_HEADER = "x-origin-secret"
MAX_BODY_BYTES = 64_000  # 16,000 characters of messages, UTF-8, plus JSON: generous
DEFAULT_CORE = "src.chat.dummy_core:DummyCore"


CLIENT_IP_HEADER = "x-client-ip"  # set by the Worker from CF-Connecting-IP


def _error(err: RequestError) -> JSONResponse:
    headers = {"Retry-After": str(err.retry_after)} if err.retry_after is not None else None
    return JSONResponse(err.body(), status_code=err.status, headers=headers)


def create_app(
    core: ChatCore,
    graphs: GraphLoader,
    *,
    origin_secret: str,
    limits: DynamoLimits | None = None,
    ping_seconds: float = PING_SECONDS,
) -> FastAPI:
    """``limits=None`` turns rate limits and the spend cap off (local development only)."""
    if not origin_secret:
        raise ValueError("origin_secret must be set: without it anyone could call the API")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def record_usage(usage: Usage) -> None:
        try:
            await asyncio.to_thread(limits.record_usage, usage)
        except Exception:  # the answer was delivered; a missed record only under-counts
            log.exception("couldn't record chat spend")

    @app.get("/healthz")
    async def healthz():
        """The Lambda Web Adapter waits for this before passing on the first request."""
        return {"ok": True}

    @app.post("/api/v1/chat")
    async def chat(request: Request):
        sent = request.headers.get(SECRET_HEADER, "")
        if not secrets.compare_digest(sent.encode(), origin_secret.encode()):
            return _error(RequestError("bad_request", 403, "Forbidden."))
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return _error(RequestError("too_long", 413, "That message is too long."))
        try:
            turn = parse_turn(json.loads(body))
        except json.JSONDecodeError:
            return _error(RequestError("bad_request", 400, "The body is not valid JSON."))
        except RequestError as err:
            return _error(err)
        if limits is not None:  # contract 6.6 #8: checked before the stream starts
            ip = request.headers.get(CLIENT_IP_HEADER) or (request.client and request.client.host)
            try:
                await asyncio.to_thread(limits.check_budget)
                await asyncio.to_thread(limits.count_question, client_key(ip or "", origin_secret))
            except RequestError as err:
                return _error(err)
        try:
            graph = await asyncio.to_thread(graphs.get)
        except Exception:
            log.exception("no graph available")
            return _error(RequestError("upstream", 502, "The map data couldn't be loaded."))
        return StreamingResponse(
            run_turn(
                turn,
                core,
                graph,
                ping_seconds=ping_seconds,
                on_usage=record_usage if limits is not None else None,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


def load_core(spec: str) -> ChatCore:
    """`module:ClassName` -> an instance (so the core is chosen by configuration)."""
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)()


def origin_secret_from_env() -> str:
    """CHAT_ORIGIN_SECRET (local), or read once at start-up from the SSM SecureString named
    by CHAT_ORIGIN_SECRET_PARAM (Lambda). The value is never in Terraform or in the code."""
    if secret := os.environ.get("CHAT_ORIGIN_SECRET"):
        return secret
    if name := os.environ.get("CHAT_ORIGIN_SECRET_PARAM"):
        import boto3  # only on Lambda (the runtime provides it)

        response = boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)
        return response["Parameter"]["Value"]
    return ""


def create_default_app() -> FastAPI:
    """The app as deployed, configured by environment variables: CHAT_ORIGIN_SECRET or
    CHAT_ORIGIN_SECRET_PARAM (one is required), CHAT_TABLE (unset: no limits, local development
    only), CHAT_GRAPH_BASE_URL, CHAT_CORE, and the limits in src/chat/limits.py."""
    logging.basicConfig(level=logging.INFO)
    table = os.environ.get("CHAT_TABLE")
    if not table:
        log.warning("CHAT_TABLE not set: rate limits and the spend cap are OFF (local only)")
    return create_app(
        load_core(os.environ.get("CHAT_CORE", DEFAULT_CORE)),
        GraphLoader(os.environ.get("CHAT_GRAPH_BASE_URL", DEFAULT_BASE_URL)),
        origin_secret=origin_secret_from_env(),
        limits=DynamoLimits(table, LimitSettings.from_env()) if table else None,
    )
