"""Lambda handlers for the scraper state machine (docs/web_scraper_design.md, stage 4).

One package, three handlers, the same steps as a local run (``src.scrapers.cli``):

    plan    {"platform": "BoilerRoom", "max_fetches"?: 150, "force"?: [...]} -> RunState
    fetch   RunState -> RunState            (one page; the state machine loops until "done")
    commit  RunState -> {"runId", "committed", "counts", "requests", "limitReached", ...}
            (raises if quality failed; the state machine takes "requests" off the budget)

The state machine waits between ``fetch`` calls (the crawl delay); the client's own delay is a
second guard when a warm Lambda is reused. Bronze lives in the private bucket named by
``BRONZE_BUCKET``; credentials come from the Lambda's role. The account cookie comes from the
SSM SecureString named by ``COOKIE_PARAMETER`` (created by hand, not by Terraform, so the value
never reaches the state file); without it the client is anonymous. A logged-in client is kept
while the Lambda stays warm; an anonymous one looks for the parameter again on every call, so a
parameter created after a cold start is used straight away. (A renewed cookie is picked up as
Lambdas are replaced, or right away after a deploy.)
"""

from __future__ import annotations

import logging
import os

from src.scrapers import cli, recheck
from src.scrapers.bronze_store import BronzeStore
from src.scrapers.http import PoliteClient
from src.scrapers.platforms import get_platform

logging.getLogger().setLevel(logging.INFO)

_client: PoliteClient | None = None  # reused while the Lambda stays warm (robots.txt cached)


class RunNotCommitted(RuntimeError):
    """A critical quality check failed: the run's files are kept, but it was not committed."""


def _store() -> BronzeStore:
    from src.storage import S3Storage  # boto3 comes from the Lambda runtime

    return BronzeStore(S3Storage(os.environ["BRONZE_BUCKET"]))


def _cookie() -> str | None:
    name = os.environ.get("COOKIE_PARAMETER")
    if not name:
        return None
    import boto3  # from the Lambda runtime

    ssm = boto3.client("ssm")
    try:
        return ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        logging.warning("No %s parameter: scraping anonymously", name)
        return None


def _get_client() -> PoliteClient:
    global _client
    if _client is None or not _client.logged_in:
        cookie = _cookie()
        if _client is None or cookie:
            _client = cli.tracklists_client(cookie)
    logging.info("1001tracklists client: %s", "logged in" if _client.logged_in else "anonymous")
    return _client


def plan(event: dict, context=None, *, store=None, client=None) -> dict:
    platform = get_platform(event["platform"])
    force = frozenset(
        f if ":" in f else f"{platform.site}:{f}" for f in event.get("force", []) or []
    )
    state = cli.plan_step(
        store or _store(),
        client or _get_client(),
        platform,
        force=force,
        max_fetches=int(event.get("max_fetches", recheck.DEFAULT_MAX_FETCHES)),
    )
    return state.to_dict()


def fetch(event: dict, context=None, *, store=None, client=None) -> dict:
    state = cli.RunState.from_dict(event)
    return cli.fetch_step(store or _store(), client or _get_client(), state).to_dict()


def commit(event: dict, context=None, *, store=None) -> dict:
    result = cli.commit_step(store or _store(), cli.RunState.from_dict(event))
    summary = {
        "runId": result.run.run_id,
        "platform": result.run.platform,
        "committed": result.committed,
        "counts": result.counts,
        "requests": result.requests,  # listing + pages: the state machine's budget
        "limitReached": result.limit_reached,  # stopped at the site's access limit
        "failedChecks": [
            c["name"]
            for c in result.quality["checks"]
            if c["level"] == "critical" and not c["passed"]
        ],
    }
    if not result.committed:
        # Fail the execution, so the CloudWatch alarm on failed executions fires.
        raise RunNotCommitted(str(summary))
    return summary
