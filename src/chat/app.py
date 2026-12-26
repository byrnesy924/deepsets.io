"""The chat API (contract 6.1-6.4): FastAPI, run on AWS Lambda by the Lambda Web Adapter.

    POST /api/v1/chat           one turn, streamed as SSE
    POST /api/v1/chat/feedback  (backend build plan step 4.11)

Only the site's Cloudflare Worker may call it: the Worker adds the shared secret header
(`X-Origin-Secret`); anything else gets 403 (contract 6.6 #9). Checks that refuse a turn
(secret, size, shape) run before the stream starts, so they come back as an HTTP status with
`{"error": {code, message}}` (contract 6.4).

Local run: ``src/chat_local.py`` (this app with the Lambda's settings pointed at local data):

    uv run python -m src.chat_local serve
    uv run python -m src.chat_local ask "Who is Ben UFO linked to?"   # second terminal
"""

import asyncio
import importlib
import json
import logging
import os
import secrets
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from src.chat.core import ChatCore, OffTopicStanding
from src.chat.events import Usage
from src.chat.feedback import DynamoFeedback, parse_feedback
from src.chat.graph import DEFAULT_BASE_URL, GraphLoader
from src.chat.harness import PING_SECONDS, run_turn
from src.chat.limits import (
    DynamoLimits,
    DynamoStrikes,
    LimitSettings,
    MemoryStrikes,
    OffTopicStrikes,
    client_key,
)
from src.chat.llm import get_client
from src.chat.request import RequestError, parse_turn
from src.chat.sets import SetListsLoader
from src.chat.telemetry import TurnSummary, print_turn

log = logging.getLogger(__name__)

SECRET_HEADER = "x-origin-secret"
MAX_BODY_BYTES = 64_000  # 16,000 characters of messages, UTF-8, plus JSON: generous
DEFAULT_CORE = "src.chat.core:AnthropicCore"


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
    feedback: DynamoFeedback | None = None,
    set_lists: SetListsLoader | None = None,
    strikes: OffTopicStrikes | None = None,
    ping_seconds: float = PING_SECONDS,
) -> FastAPI:
    """``limits=None`` / ``feedback=None``: no rate limits or spend cap, feedback only logged
    (local development only). ``set_lists=None``: the core gets the graph only.
    ``strikes=None``: the off-topic lockout is off."""
    if not origin_secret:
        raise ValueError("origin_secret must be set: without it anyone could call the API")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def record_usage(usage: Usage) -> None:
        try:
            await asyncio.to_thread(limits.record_usage, usage)
        except Exception:  # the answer was delivered; a missed record only under-counts
            log.exception("couldn't record chat spend")

    prices = limits.settings if limits is not None else LimitSettings()

    def log_turn(summary: TurnSummary) -> None:
        """One EMF line per turn (5.1), priced like the spend cap prices it."""
        cost = prices.cost_usd_micros(summary.usage) if summary.usage else 0
        print_turn(summary, cost)

    def strike_recorder(client: str):
        async def on_triage(query_type: str) -> None:
            if query_type != "off_topic":
                return
            try:
                await asyncio.to_thread(strikes.record, client)
            except Exception:  # the turn goes on; a missed strike only under-counts
                log.exception("couldn't record an off-topic strike")

        return on_triage

    async def read_json(request: Request) -> object:
        """The checks every endpoint shares: the Worker's secret, size, JSON. Raises."""
        sent = request.headers.get(SECRET_HEADER, "")
        if not secrets.compare_digest(sent.encode(), origin_secret.encode()):
            raise RequestError("bad_request", 403, "Forbidden.")
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            raise RequestError("too_long", 413, "That message is too long.")
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            raise RequestError("bad_request", 400, "The body is not valid JSON.") from None

    def visitor(request: Request) -> str:
        ip = request.headers.get(CLIENT_IP_HEADER) or (request.client and request.client.host)
        return client_key(ip or "", origin_secret)

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        """The Lambda Web Adapter waits for this before passing on the first request."""
        return {"ok": True}

    @app.post("/api/v1/chat/feedback")
    async def chat_feedback(request: Request) -> Response:
        """Contract 6.5: 204, idempotent per messageId (a re-send replaces the rating)."""
        try:
            item = parse_feedback(await read_json(request))
            client = visitor(request)
            if limits is not None:
                await asyncio.to_thread(limits.count_feedback, client)
        except RequestError as err:
            return _error(err)
        if feedback is None:
            log.info("feedback (not stored, no table): %s %s", item.message_id, item.rating)
        else:
            try:
                await asyncio.to_thread(feedback.save, item, client)
            except Exception:
                log.exception("couldn't store feedback")
                return _error(RequestError("internal", 500, "Something went wrong."))
        return Response(status_code=204)

    @app.post("/api/v1/chat")
    async def chat(request: Request) -> Response:
        try:
            turn = parse_turn(await read_json(request))
            client = visitor(request)
            if limits is not None:  # contract 6.6 #8: checked before the stream starts
                await asyncio.to_thread(limits.check_budget)
            if strikes is not None:  # before count_question: a locked-out visitor uses none up
                used = await asyncio.to_thread(strikes.check, client)
                standing = OffTopicStanding(used, strikes.limit, strikes.hours)
                turn = replace(turn, off_topic=standing)
            if limits is not None:
                await asyncio.to_thread(limits.count_question, client)
        except RequestError as err:
            return _error(err)
        try:
            graph = await asyncio.to_thread(graphs.get)
        except Exception:
            log.exception("no graph available")
            return _error(RequestError("upstream", 502, "The map data couldn't be loaded."))
        sets = None
        if set_lists is not None:  # helpful, not essential: without it, answer from the graph
            try:
                sets = await asyncio.to_thread(set_lists.get)
            except Exception:
                log.exception("set lists unavailable; answering from the graph only")
        return StreamingResponse(
            run_turn(
                turn,
                core,
                graph,
                sets=sets,
                ping_seconds=ping_seconds,
                on_usage=record_usage if limits is not None else None,
                on_triage=strike_recorder(client) if strikes is not None else None,
                on_turn=log_turn,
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
        # Same defence as the Worker's clean(): a BOM or whitespace never belongs in a secret.
        return response["Parameter"]["Value"].lstrip(chr(0xFEFF)).strip()
    return ""


def set_lists_from_env() -> SetListsLoader | None:
    """The gold file (src/export_chat_sets.py) from the private bucket CHAT_SETS_BUCKET (Lambda),
    or the folder CHAT_SETS_DIR holding ``gold/`` (local, e.g. data/processed). Neither: None
    (graph-only answers)."""
    from src.storage import LocalStorage, S3Storage  # boto3: the Lambda runtime provides it

    if bucket := os.environ.get("CHAT_SETS_BUCKET"):
        return SetListsLoader(S3Storage(bucket))
    if folder := os.environ.get("CHAT_SETS_DIR"):
        return SetListsLoader(LocalStorage(Path(folder)))
    log.warning("CHAT_SETS_BUCKET / CHAT_SETS_DIR not set: no sets or tracklists")
    return None


def create_default_app() -> FastAPI:
    """The app as deployed, configured by environment variables: CHAT_ORIGIN_SECRET or
    CHAT_ORIGIN_SECRET_PARAM (one is required), CHAT_TABLE (unset: no limits, local development
    only), CHAT_GRAPH_BASE_URL, CHAT_SETS_BUCKET or CHAT_SETS_DIR, CHAT_CORE, and the limits
    in src/chat/limits.py (CHAT_OFF_TOPIC_LOCKOUT is the off-topic lockout's toggle). The model's
    key is ANTHROPIC_API_KEY (local) or ANTHROPIC_API_KEY_PARAM, an SSM SecureString (Lambda)."""
    logging.basicConfig(level=logging.INFO)
    if os.environ.get("ANTHROPIC_API_KEY_PARAM"):
        get_client()  # read the key now: a wrong name or denied read stops start-up, as for the
        # origin secret, and shows in the logs, not as an error on the first visitor's question
    table = os.environ.get("CHAT_TABLE")
    if not table:
        log.warning("CHAT_TABLE not set: rate limits and the spend cap are OFF (local only)")
    settings = LimitSettings.from_env()
    strikes: OffTopicStrikes | None = None
    if settings.off_topic_lockout:
        # TODO(remove): MemoryStrikes is for local testing only (no table); drop this branch
        # when MemoryStrikes goes.
        strikes = DynamoStrikes(table, settings) if table else MemoryStrikes(settings)
        log.info("off-topic lockout ON: %s strikes, %s h", settings.off_topic_limit,
                 settings.lockout_hours)  # fmt: skip
    return create_app(
        load_core(os.environ.get("CHAT_CORE", DEFAULT_CORE)),
        GraphLoader(os.environ.get("CHAT_GRAPH_BASE_URL", DEFAULT_BASE_URL)),
        origin_secret=origin_secret_from_env(),
        limits=DynamoLimits(table, settings) if table else None,
        feedback=DynamoFeedback(table) if table else None,
        set_lists=set_lists_from_env(),
        strikes=strikes,
    )
