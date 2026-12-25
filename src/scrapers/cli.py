"""Run the scraper locally: discover -> plan -> fetch -> parse -> quality -> commit.

    uv run python -m src.scrapers.cli run --platform BoilerRoom --dry-run
    uv run python -m src.scrapers.cli run --platform BoilerRoom [--max-fetches 150]
    uv run python -m src.scrapers.cli run --platform Mixmag KioskRadio     # several, in turn
    uv run python -m src.scrapers.cli run --platform all                    # every platform
    uv run python -m src.scrapers.cli run --platform all --budget 100       # requests, shared
    uv run python -m src.scrapers.cli seed-cache --platform BoilerRoom   # one-off migration
    uv run python -m src.scrapers.cli reparse --platform BoilerRoom      # after a parser change
    uv run python -m src.scrapers.cli recover --platform BoilerRoom --run-id <id> [--s3 <bucket>]
    uv run python -m src.scrapers.cli run --platform BoilerRoom --anonymous  # without the cookie

``--budget`` caps the requests to the site for the whole command (listing requests included),
shared across the platforms: 1001tracklists answers ~48 set pages, then refuses for hours.

Output: the bronze layout under ``data/raw/bronze/`` (docs/web_scraper_design.md). Each step
is a function taking a ``BronzeStore`` and a client, so tests drive it with fakes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from src.scrapers import recheck
from src.scrapers.bronze_store import MANIFEST, QUALITY, BronzeStore, RunRef, compact_ts
from src.scrapers.http import LIMIT_STATUSES, BlockedError, PoliteClient
from src.scrapers.models import (
    BRONZE_SCHEMA_VERSION,
    FetchLogRow,
    IndexEntry,
    ParsedSet,
    Platform,
    SetRef,
)
from src.scrapers.platforms import get_platforms
from src.scrapers.quality import run_checks
from src.scrapers.sites import onethousandone as site
from src.storage import LocalStorage
from src.utils.data_loading import PATHS

logger = logging.getLogger(__name__)

MAX_CONSECUTIVE_CHALLENGES = 5  # bot-check pages in a row: stop, like repeated 403s
# Requests to 1001tracklists per command / execution, shared across platforms (listing
# requests included). The site answered ~48 set pages per visitor, then 401s for 2-8 hours
# (2026-12-09). 100 (2026-12-10): anonymously the run stops at that limit after ~48 pages
# (one 401, no retries; the pages are kept); a logged-in account, if the site agrees, may
# allow the rest.
DEFAULT_BUDGET = 100


# The project account's session cookie (1001tracklists agreed, 2026-12-10): the browser's
# whole ``Cookie`` request header for www.1001tracklists.com. Locally from .env; on AWS from
# the SSM parameter named by COOKIE_PARAMETER (src/scrapers/aws_lambda.py).
COOKIE_ENV = "TRACKLISTS_COOKIE"
COOKIE_HOST = "www.1001tracklists.com"
EXPIRED_HINT = (
    "; the account cookie was sent, so it has probably expired: renew it "
    "(TRACKLISTS_COOKIE in .env / the SSM parameter; docs/pipeline_map.md runbook S)"
)


def tracklists_client(cookie: str | None = None) -> PoliteClient:
    """The 1001tracklists client: its access-limit answers end the run (no retries)."""
    return PoliteClient(
        allowed_hosts={COOKIE_HOST},
        limit_statuses=LIMIT_STATUSES,
        cookie=cookie,
        cookie_host=COOKIE_HOST,
    )


def local_cookie() -> str | None:
    """The cookie from the environment or the project's .env (gitignored)."""
    from dotenv import load_dotenv  # lazy: not in the Lambda package

    load_dotenv(PATHS.env_file)
    return os.environ.get(COOKIE_ENV) or None


def _limit_note(client) -> str:
    """Say whether the account cookie was sent, so the alert says what to do."""
    return EXPIRED_HINT if getattr(client, "logged_in", False) else "; sent anonymously (no cookie)"


def platform_cap(budget_left: int, platforms_left: int) -> int:
    """Pages this platform may fetch: an even share of what's left of the budget, minus its
    listing request. Unused shares roll forward to the later platforms. (The state machine
    computes the same in JSONata: infra/pipeline/scraper.tf.)"""
    return budget_left // max(platforms_left, 1) - 1


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class RunResult:
    run: RunRef
    committed: bool
    quality: dict
    counts: dict
    limit_reached: str | None = None  # stopped early at the site's access limit

    @property
    def requests(self) -> int:
        """Requests to the site: the listing (when there was one) plus every page attempt."""
        listing = 1 if self.counts.get("discovered") is not None else 0
        return listing + self.counts["fetched"] + self.counts["fetchFailed"]


BUILD_INFO = Path(__file__).with_name("_build_info.json")  # written into the Lambda zip


def _git() -> dict:
    """The code's commit: from git locally, from the build info in the Lambda package."""
    if BUILD_INFO.exists():
        return json.loads(BUILD_INFO.read_text(encoding="utf-8"))
    from src.silver import git_revision  # lazy: keeps the scraper import light

    return git_revision()


def _previous_runs(store: BronzeStore, run: RunRef, mode: str, parsed: list[ParsedSet]) -> dict:
    """What the quality checks compare with: the last full listing's set count, and the newest
    ``tracklist_hash`` per set from the committed runs (this run isn't committed yet). Reparses
    and index-only runs fetch nothing, so they compare with nothing."""
    if mode in ("reparse", "seed_index"):
        return {}
    previous_discovered = None
    for ref in reversed(store.committed_runs(run.site, run.platform)):
        counts = store.manifest(ref).get("counts", {})
        if counts.get("discoveryStopReason") == "end_of_listing" and counts.get("discovered"):
            previous_discovered = counts["discovered"]
            break
    previous_hashes = None
    if parsed:
        sets = store.all_rows(run.site, run.platform, "sets")
        newest = sets.sort_values(["fetched_at", "parser_version", "run_id"]).groupby("set_id")
        previous_hashes = newest["tracklist_hash"].last().to_dict()
    return {"previous_discovered": previous_discovered, "previous_hashes": previous_hashes}


def write_run(
    store: BronzeStore,
    run: RunRef,
    *,
    mode: str,
    started_at: datetime,
    parsed: list[ParsedSet],
    fetch_log: list[FetchLogRow],
    index_rows: list | None,
    discovered: int | None,
    aborted: str | None = None,
    discovery_stop: str | None = None,
    now=_now,
    index_file: dict | None = None,
    limit_reached: str | None = None,
) -> RunResult:
    """Write a run's tables and quality report; commit it only if no critical check failed.

    ``index_file`` instead of ``index_rows``: the run's ``set_index`` was written earlier (by
    ``plan_step``) and this is its manifest entry."""
    quality = run_checks(
        mode=mode,
        discovered=discovered,
        fetch_log=fetch_log,
        parsed=parsed,
        aborted=aborted,
        discovery_stop=discovery_stop,
        limit_reached=limit_reached,
        **_previous_runs(store, run, mode, parsed),
    )
    files = {
        "set_index": (
            index_file if index_rows is None else store.write_table(run, "set_index", index_rows)
        ),
        "fetch_log": store.write_table(run, "fetch_log", fetch_log),
        "sets": store.write_table(run, "sets", [p.set_row for p in parsed]),
        "set_links": store.write_table(run, "set_links", [lk for p in parsed for lk in p.links]),
        "tracklists": store.write_table(run, "tracklists", [t for p in parsed for t in p.tracks]),
    }
    store.write_json(run, QUALITY, quality)
    counts = {
        "discovered": discovered,
        "discoveryStopReason": discovery_stop,
        "fetched": sum(f.outcome == "ok" for f in fetch_log),
        "fetchFailed": sum(f.outcome not in ("ok", "cache") for f in fetch_log),
        "fromCache": sum(f.outcome == "cache" for f in fetch_log),
        "parsed": len(parsed),
        "tracks": sum(len(p.tracks) for p in parsed),
    }
    committed = quality["status"] == "pass"
    if committed:
        manifest = {
            "bronzeSchemaVersion": BRONZE_SCHEMA_VERSION,
            "runId": run.run_id,
            "mode": mode,
            "site": run.site,
            "platform": run.platform,
            "startedAt": started_at.isoformat(),
            "finishedAt": now().isoformat(),
            **_git(),
            "parserVersion": site.PARSER_VERSION,
            "counts": counts,
            "quality": {"status": quality["status"], "warnings": quality["warnings"]},
            "files": files,
        }
        store.commit(run, manifest)
    else:
        failed = [
            c["name"] for c in quality["checks"] if c["level"] == "critical" and not c["passed"]
        ]
        logger.error("Quality failed (%s); run %s NOT committed", ", ".join(failed), run.run_id)
    return RunResult(run, committed, quality, counts, limit_reached)


def _stored(store: BronzeStore, platform: Platform) -> dict[str, recheck.StoredSet]:
    current = store.current_view(platform.site, platform.platform)["sets"]
    history = store.all_rows(platform.site, platform.platform, "sets")
    return recheck.stored_sets(history, current)


def backlog(store: BronzeStore, platform: Platform, exclude: set[str]) -> list[IndexEntry]:
    """Sets found by an earlier discovery (any committed run's ``set_index``) that bronze
    still has no parse for, minus ``exclude``. Lets a run fetch them without walking the
    listing again: the walk can be cut short by the site's access limit or the fetch cap."""
    rows = store.all_rows(platform.site, platform.platform, "set_index")
    if rows.empty:
        return []
    rows = (
        rows[~rows["set_id"].isin(exclude)]
        .sort_values("run_id")
        .drop_duplicates("set_id", keep="last")
    )

    def value(v):
        return None if pd.isna(v) else v

    return [
        IndexEntry(
            site=r.site,
            platform=r.platform,
            site_set_id=r.site_set_id,
            set_url=r.set_url,
            set_title=value(r.set_title) or "",
            listing_set_date=value(r.listing_set_date),
            listing_ided_count=None if pd.isna(r.listing_ided_count) else int(r.listing_ided_count),
            listing_track_count=(
                None if pd.isna(r.listing_track_count) else int(r.listing_track_count)
            ),
            has_youtube=False,
            has_soundcloud=False,
        )
        for r in rows.itertuples(index=False)
    ]


def plan_run(
    store: BronzeStore,
    client,
    platform: Platform,
    *,
    force: frozenset[str] = frozenset(),
    max_fetches: int = recheck.DEFAULT_MAX_FETCHES,
    listing_count: int = site.FULL_LISTING_COUNT,
    now=_now,
    discovery: site.Discovery | None = None,
) -> tuple[list[recheck.Decision], site.Discovery]:
    """Discover (unless a ``discovery`` is given, e.g. from a saved index page), add the
    backlog, and apply the recheck rules."""
    stored = _stored(store, platform)
    if discovery is None:
        discovery = site.discover(client, platform, count=listing_count)
    if not discovery.complete:
        logger.warning(
            "Listing incomplete (%s) after %d sets",
            discovery.stop_reason,
            len(discovery.entries),
        )
    found = {e.set_id for e in discovery.entries}
    entries = discovery.entries + backlog(store, platform, exclude=found | set(stored))
    decisions = recheck.plan(entries, stored, now(), force=force, max_fetches=max_fetches)
    return decisions, discovery


# ---------------------------------------------------------------- the run, as three steps
# plan_step -> fetch_step (once per page) -> commit_step. Locally ``scrape`` loops over them
# and the client's crawl delay paces the requests; on AWS each step is a Lambda and a Step
# Functions Wait state paces them (docs/web_scraper_design.md, stage 4). Between steps the
# only state is ``RunState`` (small JSON) plus the run's work files in bronze.

WORK_PLAN = "_work/plan.json"


def _work_fetch(cursor: int) -> str:
    return f"_work/fetch/{cursor:05d}.json"


@dataclass
class RunState:
    """Progress of one run, passed from step to step (the Step Functions state)."""

    site: str
    platform: str
    run_id: str
    started_at: str
    discovered: int
    discovery_stop: str
    to_fetch: int
    index_file: dict = field(default_factory=dict)
    cursor: int = 0  # next item of the plan to fetch
    streak: int = 0  # bot-check pages or 403s in a row
    aborted: str | None = None
    limit_reached: str | None = None  # the site's access limit: stop, keep what was fetched
    done: bool = False

    @property
    def run(self) -> RunRef:
        return RunRef(self.site, self.platform, self.run_id)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> RunState:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


def plan_step(
    store: BronzeStore,
    client,
    platform: Platform,
    *,
    force: frozenset[str] = frozenset(),
    max_fetches: int = recheck.DEFAULT_MAX_FETCHES,
    listing_count: int = site.FULL_LISTING_COUNT,
    now=_now,
) -> RunState:
    """Discover and plan; write the run's ``set_index`` and the list of pages to fetch."""
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    decisions, discovery = plan_run(
        store,
        client,
        platform,
        force=force,
        max_fetches=max_fetches,
        listing_count=listing_count,
        now=now,
    )
    limit_reached = None
    if listing_limited(discovery.stop_reason):
        # The listing request itself hit the limit: page requests would too.
        limit_reached = f"listing request: {discovery.stop_reason}{_limit_note(client)}"
    todo = [
        {"site_set_id": d.ref.site_set_id, "set_url": d.ref.set_url, "reason": d.reason}
        for d in decisions
        if d.to_fetch and limit_reached is None
    ]
    index_file = store.write_table(run, "set_index", [d.index_row(started_at) for d in decisions])
    store.write_json(run, WORK_PLAN, {"items": todo})
    logger.info(
        "Run %s: %d sets listed (%s), %d to fetch",
        run.run_id,
        len(discovery.entries),
        discovery.stop_reason,
        len(todo),
    )
    return RunState(
        site=platform.site,
        platform=platform.platform,
        run_id=run.run_id,
        started_at=started_at.isoformat(),
        discovered=len(discovery.entries),
        discovery_stop=discovery.stop_reason,
        to_fetch=len(todo),
        index_file=index_file,
        limit_reached=limit_reached,
        done=not todo,
    )


def listing_limited(stop_reason: str | None) -> bool:
    """Did discovery stop at the site's access limit (JSON message or a limit status)?"""
    return bool(stop_reason) and (
        stop_reason == "access_limit" or stop_reason.startswith("error: limited")
    )


def _read_json(store: BronzeStore, run: RunRef, name: str) -> dict:
    data = store.storage.get(run.key(name))
    if data is None:
        raise FileNotFoundError(run.key(name))
    return json.loads(data)


def fetch_step(store: BronzeStore, client, state: RunState, *, now=_now) -> RunState:
    """Fetch the next page of the plan: store its HTML (never a bot-check page) and its fetch
    log row. Stops the run after ``MAX_CONSECUTIVE_CHALLENGES`` bot-check pages or 403s, and
    at the first sign of the site's access limit (keeping the pages fetched before it)."""
    if state.done:
        return state
    run = state.run
    item = _read_json(store, run, WORK_PLAN)["items"][state.cursor]
    ref = SetRef(state.site, state.platform, item["site_set_id"], item["set_url"])
    key = sha = size = None
    try:
        result = client.get(ref.set_url)
    except BlockedError as exc:
        result = None
        state.aborted = str(exc)
        row = FetchLogRow(ref.set_id, ref.set_url, now(), 403, "blocked", None, None, None)
    if result is not None:
        if result.ok and site.is_challenge_page(result.body.decode("utf-8", "replace")):
            result = replace(result, outcome="challenge", body=None)
        if result.ok:
            state.streak = 0
            key = store.put_html(ref.site, ref.site_set_id, result.fetched_at, result.body)
            sha, size = hashlib.sha256(result.body).hexdigest(), len(result.body)
        elif result.outcome in ("challenge", "blocked"):
            state.streak += 1
        row = FetchLogRow(
            ref.set_id,
            ref.set_url,
            result.fetched_at,
            result.http_status,
            result.outcome,
            key,
            sha,
            size,
        )
    store.write_json(run, _work_fetch(state.cursor), asdict(row))
    logger.info(
        "[%d/%d] %s %s (%s)",
        state.cursor + 1,
        state.to_fetch,
        row.outcome,
        ref.set_id,
        item["reason"],
    )
    state.cursor += 1
    if row.outcome == "limited":
        state.limit_reached = (
            f"HTTP {row.http_status} on page {state.cursor} of {state.to_fetch} ({ref.set_id})"
            + _limit_note(client)
        )
        logger.warning("Stopping at the site's access limit: %s", state.limit_reached)
    if state.aborted is None and state.streak >= MAX_CONSECUTIVE_CHALLENGES:
        state.aborted = f"{state.streak} bot-check pages or 403s in a row"
    if state.aborted:
        logger.error("Stopping: %s; the site is refusing us", state.aborted)
    state.done = (
        state.aborted is not None
        or state.limit_reached is not None
        or state.cursor >= state.to_fetch
    )
    return state


def commit_step(store: BronzeStore, state: RunState, *, now=_now) -> RunResult:
    """Parse every page this run stored, write the tables and quality report, and commit the
    run if no critical check failed."""
    run = state.run
    fetch_log, parsed = [], []
    for cursor in range(state.cursor):
        data = _read_json(store, run, _work_fetch(cursor))
        data["fetched_at"] = datetime.fromisoformat(data["fetched_at"])
        row = FetchLogRow(**data)
        fetch_log.append(row)
        if row.outcome == "ok":
            ref = site.set_ref_from_url(row.set_url, state.platform)
            parsed.append(
                site.parse(
                    store.read_html(row.html_key),
                    ref,
                    source_html_key=row.html_key,
                    fetched_at=row.fetched_at,
                    parsed_at=now(),
                )
            )
    return write_run(
        store,
        run,
        mode="incremental",
        started_at=datetime.fromisoformat(state.started_at),
        parsed=parsed,
        fetch_log=fetch_log,
        index_rows=None,
        index_file=state.index_file,
        discovered=state.discovered,
        aborted=state.aborted,
        discovery_stop=state.discovery_stop,
        now=now,
        limit_reached=state.limit_reached,
    )


def scrape(
    store: BronzeStore,
    client,
    platform: Platform,
    *,
    force: frozenset[str] = frozenset(),
    max_fetches: int = recheck.DEFAULT_MAX_FETCHES,
    listing_count: int = site.FULL_LISTING_COUNT,
    now=_now,
) -> RunResult:
    """One whole run locally: the same three steps the AWS state machine runs."""
    state = plan_step(
        store,
        client,
        platform,
        force=force,
        max_fetches=max_fetches,
        listing_count=listing_count,
        now=now,
    )
    while not state.done:
        state = fetch_step(store, client, state, now=now)
    return commit_step(store, state, now=now)


def seed_index(store: BronzeStore, platform: Platform, index_file: Path, *, now=_now) -> RunResult:
    """Record every set on a saved, fully scrolled listing page (no requests). The sets join
    the backlog, so later runs fetch them without walking the live listing."""
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    html = Path(index_file).read_bytes().decode("utf-8", "replace")
    discovery = site.Discovery(site.parse_index(html, platform.platform), "saved_index")
    decisions, _ = plan_run(store, None, platform, max_fetches=0, now=now, discovery=discovery)
    logger.info("Saved index %s: %d sets", index_file, len(discovery.entries))
    return write_run(
        store,
        run,
        mode="seed_index",
        started_at=started_at,
        parsed=[],
        fetch_log=[],
        index_rows=[d.index_row(started_at) for d in decisions],
        discovered=len(discovery.entries),
        discovery_stop=discovery.stop_reason,
        now=now,
    )


def seed_cache(store: BronzeStore, platform: Platform, cache_dir: Path, *, now=_now) -> RunResult:
    """One-off migration of the legacy HTML cache (cp1252, name-keyed) into bronze."""
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    newest: dict[str, tuple[datetime, str, object]] = {}
    skipped = 0
    for path in sorted(Path(cache_dir).glob("*.html")):
        html = path.read_bytes().decode("cp1252", "replace")
        url = site.canonical_url(html)
        if url is None or "/tracklist/" not in url:
            skipped += 1
            logger.warning("No canonical tracklist URL in %s; skipped", path.name)
            continue
        if site.is_challenge_page(html):
            skipped += 1
            logger.warning("Bot-check page cached for %s; skipped (will be fetched)", path.name)
            continue
        ref = site.set_ref_from_url(url, platform.platform)
        fetched_at = datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(microsecond=0)
        if ref.set_id not in newest or fetched_at > newest[ref.set_id][0]:
            newest[ref.set_id] = (fetched_at, html, ref)

    parsed, fetch_log = [], []
    for fetched_at, html, ref in newest.values():
        data = html.encode("utf-8")
        key = store.put_html(ref.site, ref.site_set_id, fetched_at, data)
        p = site.parse(html, ref, source_html_key=key, fetched_at=fetched_at, parsed_at=now())
        if site.cache_lost_characters(p):
            p = replace(
                p,
                set_row=replace(
                    p.set_row, parse_warnings=[*p.set_row.parse_warnings, "cache_encoding_lossy"]
                ),
            )
        parsed.append(p)
        fetch_log.append(
            FetchLogRow(
                ref.set_id,
                ref.set_url,
                fetched_at,
                None,
                "cache",
                key,
                hashlib.sha256(data).hexdigest(),
                len(data),
            )
        )
    logger.info("Seeding %d sets from %s (%d files skipped)", len(parsed), cache_dir, skipped)
    return write_run(
        store,
        run,
        mode="seed",
        started_at=started_at,
        parsed=parsed,
        fetch_log=fetch_log,
        index_rows=[],
        discovered=None,
        now=now,
    )


def recover(store: BronzeStore, platform: Platform, run_id: str, *, now=_now) -> RunResult:
    """Commit the pages an uncommitted run fetched, as a new run (no requests).

    For a run that failed after fetching good pages (e.g. stopped by the site's access limit
    before that stop kept what was fetched): its ``_work/fetch`` records name the stored HTML.
    Only the ``ok`` pages are kept; the failed run's files stay as they are."""
    failed = RunRef(platform.site, platform.platform, run_id)
    if store.storage.get(failed.key(MANIFEST)) is not None:
        raise ValueError(f"run {run_id} is committed; nothing to recover")
    keys = [k for k in store.storage.list(failed.key("_work/fetch/")) if k.endswith(".json")]
    if not keys:
        raise FileNotFoundError(f"no fetch records under {failed.key('_work/fetch/')}")
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    fetch_log, parsed = [], []
    for key in sorted(keys):
        data = json.loads(store.storage.get(key))
        data["fetched_at"] = datetime.fromisoformat(data["fetched_at"])
        row = FetchLogRow(**data)
        if row.outcome != "ok":
            continue
        fetch_log.append(row)
        ref = site.set_ref_from_url(row.set_url, platform.platform)
        parsed.append(
            site.parse(
                store.read_html(row.html_key),
                ref,
                source_html_key=row.html_key,
                fetched_at=row.fetched_at,
                parsed_at=now(),
            )
        )
    logger.info("Recovering %d of %d pages from run %s", len(parsed), len(keys), run_id)
    return write_run(
        store,
        run,
        mode="recover",
        started_at=started_at,
        parsed=parsed,
        fetch_log=fetch_log,
        index_rows=[],
        discovered=None,
        now=now,
    )


def reparse(store: BronzeStore, platform: Platform, *, now=_now) -> RunResult:
    """Parse every set's newest stored page with the current parser (no requests)."""
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    current = store.current_view(platform.site, platform.platform)["sets"]
    parsed = []
    for row in current.itertuples(index=False):
        key = store.html_keys(row.site, row.site_set_id)[-1]
        ref = site.set_ref_from_url(row.set_url, row.platform)
        fetched_at = store.fetched_at_from_key(key)
        p = site.parse(
            store.read_html(key), ref, source_html_key=key, fetched_at=fetched_at, parsed_at=now()
        )
        if key == row.source_html_key and "cache_encoding_lossy" in list(row.parse_warnings):
            p = replace(
                p,
                set_row=replace(
                    p.set_row, parse_warnings=[*p.set_row.parse_warnings, "cache_encoding_lossy"]
                ),
            )
        parsed.append(p)
    return write_run(
        store,
        run,
        mode="reparse",
        started_at=started_at,
        parsed=parsed,
        fetch_log=[],
        index_rows=[],
        discovered=None,
        now=now,
    )


# ---------------------------------------------------------------- command line


def _print_plan(decisions: list[recheck.Decision], discovery: site.Discovery) -> None:
    by_reason = Counter((d.action, d.reason) for d in decisions)
    print(
        f"{len(discovery.entries)} sets in the listing (listing: {discovery.stop_reason}); "
        f"{len(decisions)} sets considered (incl. stored and backlog)"
    )
    for (action, reason), n in sorted(by_reason.items()):
        print(f"  {action:8} {reason:16} {n}")
    todo = [d for d in decisions if d.to_fetch]
    for d in todo[:15]:
        print(f"  -> {d.action} {d.ref.set_id} ({d.reason})")
    if len(todo) > 15:
        print(f"  ... and {len(todo) - 15} more")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "seed-cache", "seed-index", "reparse", "recover"):
        p = sub.add_parser(name)
        p.add_argument(
            "--platform",
            nargs="+",
            default=["BoilerRoom"],
            help="platform name(s) from src/scrapers/platforms.py, or 'all'",
        )
        p.add_argument("--root", type=Path, default=PATHS.raw.dir, help="bronze root folder")
    run_p = sub.choices["run"]
    run_p.add_argument(
        "--budget",
        type=int,
        default=DEFAULT_BUDGET,
        help="requests to the site for the whole command, shared across platforms",
    )
    run_p.add_argument(
        "--max-fetches",
        type=int,
        default=recheck.DEFAULT_MAX_FETCHES,
        help="extra cap on pages per platform",
    )
    run_p.add_argument("--force", nargs="*", default=[], help="set ids to re-fetch regardless")
    run_p.add_argument("--dry-run", action="store_true", help="discover and plan only")
    run_p.add_argument(
        "--anonymous", action="store_true", help=f"don't send the {COOKIE_ENV} cookie"
    )
    run_p.add_argument(
        "--listing-count",
        type=int,
        default=site.FULL_LISTING_COUNT,
        help="newest sets to list in the one listing request (default: all of them)",
    )
    sub.choices["seed-cache"].add_argument(
        "--cache-dir", type=Path, default=PATHS.scraper_cache.tracklist_html_dir
    )
    sub.choices["seed-index"].add_argument(
        "--index-file", type=Path, default=PATHS.scraper_cache.boiler_room_index_html
    )
    sub.choices["recover"].add_argument("--run-id", required=True, help="the uncommitted run")
    sub.choices["recover"].add_argument(
        "--s3", metavar="BUCKET", help="bronze in this bucket (default: --root)"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    platforms = get_platforms(args.platform)
    if args.command in ("seed-cache", "seed-index", "recover") and len(platforms) != 1:
        parser.error(f"{args.command} takes one platform")
    if getattr(args, "s3", None):
        from src.storage import S3Storage

        store = BronzeStore(S3Storage(args.s3))
    else:
        store = BronzeStore(LocalStorage(args.root))
    client = None
    if args.command == "run":  # one client: one crawl delay
        cookie = None if args.anonymous else local_cookie()
        client = tracklists_client(cookie)
        logged_in = getattr(client, "logged_in", False)
        print("Logged in (account cookie)" if logged_in else "Anonymous (no cookie)")
    ok = True
    budget = getattr(args, "budget", None)
    for i, platform in enumerate(platforms):
        if len(platforms) > 1:
            print(f"== {platform.platform} ({platform.index_url})")
        cap = None
        if args.command == "run":
            cap = min(args.max_fetches, platform_cap(budget, len(platforms) - i))
            if cap < 1:
                print(f"Budget used up; {platform.platform} skipped")
                continue
        platform_ok, result = _run_command(args, store, client, platform, cap)
        ok &= platform_ok
        if result is not None and args.command == "run":
            budget -= result.requests
            if result.limit_reached:
                print(
                    f"Stopped at the site's access limit ({result.limit_reached}); the rest skipped"
                )
                break
    if client is not None:
        print(f"{client.requests_made} requests made")
    return 0 if ok else 1


def _run_command(
    args, store: BronzeStore, client, platform: Platform, cap: int | None
) -> tuple[bool, RunResult | None]:
    if args.command == "seed-cache":
        result = seed_cache(store, platform, args.cache_dir)
    elif args.command == "seed-index":
        result = seed_index(store, platform, args.index_file)
    elif args.command == "reparse":
        result = reparse(store, platform)
    elif args.command == "recover":
        result = recover(store, platform, args.run_id)
    else:
        force = frozenset(f if ":" in f else f"{platform.site}:{f}" for f in args.force)
        options = dict(force=force, max_fetches=cap, listing_count=args.listing_count)
        if args.dry_run:
            options["max_fetches"] = args.max_fetches  # a dry run shows everything
            decisions, discovery = plan_run(store, client, platform, **options)
            _print_plan(decisions, discovery)
            return True, None
        result = scrape(store, client, platform, **options)
    status = "committed" if result.committed else "NOT committed (quality failed)"
    print(f"Run {result.run.run_id}: {status}; {result.counts}")
    return result.committed, result


if __name__ == "__main__":
    sys.exit(main())
