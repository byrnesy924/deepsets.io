"""Brizm run: discover -> plan -> fetch -> parse -> quality -> commit, per platform hub.

    uv run python -m src.scrapers.brizm_run --dry-run                      # plan every hub
    uv run python -m src.scrapers.brizm_run --platform BoilerRoom          # one hub
    uv run python -m src.scrapers.brizm_run --max-fetches 50               # smaller batch

Polite by default: one request at a time, 8-12 s apart (``PoliteClient``), robots.txt obeyed,
back-off on 429 / 5xx, and the run stops after five 403s or five pages without a tracklist in a
row. With the default cap of 150 fetches per hub, the first load (about 1,600 sets) takes a few
runs; after that only new sets are fetched. Output goes to the same bronze layout as the other
scrapers (``data/raw/bronze/``, gitignored).

Brizm rows have no set date, so the clean job does not read them until the set date join
exists (docs/web_scraper_design.md, "Brizm"). See ``src/scrapers/sites/brizm.py`` for the terms
this follows.

This mirrors ``src/scrapers/ryser_run.py`` with the Brizm adapter. Fold both into ``cli.py``
once it picks the adapter by ``platform.site``.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from src.scrapers import recheck
from src.scrapers.bronze_store import QUALITY, BronzeStore, RunRef, compact_ts
from src.scrapers.http import BlockedError, PoliteClient, hosts_of
from src.scrapers.models import BRONZE_SCHEMA_VERSION, FetchLogRow, ParsedSet, Platform
from src.scrapers.quality import run_checks
from src.scrapers.sites import brizm as site
from src.storage import LocalStorage
from src.utils.data_loading import PATHS

logger = logging.getLogger(__name__)

MAX_CONSECUTIVE_EMPTY = 5  # pages with no tracklist in a row: the site is serving something else
LIMITATIONS = "No set dates: not usable downstream until joined to dated sets"


def _now() -> datetime:
    return datetime.now(UTC)


def _git() -> dict:
    from src.silver import git_revision  # lazy: keeps the scraper import light

    return git_revision()


@dataclass
class RunResult:
    run: RunRef
    committed: bool
    quality: dict
    counts: dict


def write_run(
    store: BronzeStore,
    run: RunRef,
    *,
    mode: str,
    started_at: datetime,
    parsed: list[ParsedSet],
    fetch_log: list[FetchLogRow],
    index_rows: list,
    discovered: int | None,
    aborted: str | None = None,
    now=_now,
) -> RunResult:
    """Write a run's tables and quality report; commit it only if no critical check failed."""
    quality = run_checks(
        mode=mode, discovered=discovered, fetch_log=fetch_log, parsed=parsed, aborted=aborted
    )
    files = {
        "set_index": store.write_table(run, "set_index", index_rows),
        "fetch_log": store.write_table(run, "fetch_log", fetch_log),
        "sets": store.write_table(run, "sets", [p.set_row for p in parsed]),
        "set_links": store.write_table(run, "set_links", [lk for p in parsed for lk in p.links]),
        "tracklists": store.write_table(run, "tracklists", [t for p in parsed for t in p.tracks]),
    }
    store.write_json(run, QUALITY, quality)
    counts = {
        "discovered": discovered,
        "fetched": sum(f.outcome == "ok" for f in fetch_log),
        "fetchFailed": sum(f.outcome != "ok" for f in fetch_log),
        "parsed": len(parsed),
        "tracks": sum(len(p.tracks) for p in parsed),
    }
    committed = quality["status"] == "pass"
    if committed:
        store.commit(
            run,
            {
                "bronzeSchemaVersion": BRONZE_SCHEMA_VERSION,
                "runId": run.run_id,
                "mode": mode,
                "site": run.site,
                "platform": run.platform,
                "startedAt": started_at.isoformat(),
                "finishedAt": now().isoformat(),
                **_git(),
                "parserVersion": site.PARSER_VERSION,
                "attribution": site.ATTRIBUTION,
                "limitations": LIMITATIONS,
                "counts": counts,
                "quality": {"status": quality["status"], "warnings": quality["warnings"]},
                "files": files,
            },
        )
    else:
        failed = [
            c["name"] for c in quality["checks"] if c["level"] == "critical" and not c["passed"]
        ]
        logger.error("Quality failed (%s); run %s NOT committed", ", ".join(failed), run.run_id)
    return RunResult(run, committed, quality, counts)


def plan_run(
    store: BronzeStore,
    client,
    platform: Platform,
    *,
    force: frozenset[str] = frozenset(),
    max_fetches: int = recheck.DEFAULT_MAX_FETCHES,
    now=_now,
) -> tuple[list[recheck.Decision], int]:
    current = store.current_view(platform.site, platform.platform)["sets"]
    history = store.all_rows(platform.site, platform.platform, "sets")
    stored = recheck.stored_sets(history, current)
    entries = site.discover(client, platform, known_ids=set(stored))
    decisions = recheck.plan(entries, stored, now(), force=force, max_fetches=max_fetches)
    return decisions, len(entries)


def scrape(
    store: BronzeStore,
    client,
    platform: Platform,
    *,
    force: frozenset[str] = frozenset(),
    max_fetches: int = recheck.DEFAULT_MAX_FETCHES,
    now=_now,
) -> RunResult:
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    decisions, discovered = plan_run(
        store, client, platform, force=force, max_fetches=max_fetches, now=now
    )
    todo = [d for d in decisions if d.to_fetch]
    logger.info(
        "%s run %s: %d sets listed, %d to fetch",
        platform.platform,
        run.run_id,
        discovered,
        len(todo),
    )

    parsed, fetch_log = [], []
    empty = 0
    aborted = None
    for i, decision in enumerate(todo, start=1):
        ref = decision.ref
        try:
            result = client.get(ref.set_url)
        except BlockedError as exc:
            aborted = str(exc)
            logger.error("Stopping: %s", exc)
            fetch_log.append(
                FetchLogRow(ref.set_id, ref.set_url, now(), 403, "blocked", None, None, None)
            )
            break
        key = sha = size = None
        if result.ok:
            key = store.put_html(ref.site, ref.site_set_id, result.fetched_at, result.body)
            sha, size = hashlib.sha256(result.body).hexdigest(), len(result.body)
            p = site.parse(
                result.body.decode("utf-8", "replace"),
                ref,
                source_html_key=key,
                fetched_at=result.fetched_at,
                parsed_at=now(),
            )
            parsed.append(p)
            empty = empty + 1 if not p.tracks else 0
        fetch_log.append(
            FetchLogRow(
                ref.set_id,
                ref.set_url,
                result.fetched_at,
                result.http_status,
                result.outcome,
                key,
                sha,
                size,
            )
        )
        logger.info("[%d/%d] %s %s (%s)", i, len(todo), result.outcome, ref.set_id, decision.reason)
        if empty >= MAX_CONSECUTIVE_EMPTY:
            aborted = f"{empty} pages without a tracklist in a row"
            logger.error("Stopping: %s; markup changed, or the site is refusing us", aborted)
            break

    return write_run(
        store,
        run,
        mode="incremental",
        started_at=started_at,
        parsed=parsed,
        fetch_log=fetch_log,
        index_rows=[d.index_row(started_at) for d in decisions],
        discovered=discovered,
        aborted=aborted,
        now=now,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--platform",
        nargs="*",
        default=[],
        help=f"default: all ({', '.join(p.platform for p in site.PLATFORMS)})",
    )
    parser.add_argument("--root", type=Path, default=PATHS.raw.dir, help="bronze root folder")
    parser.add_argument("--max-fetches", type=int, default=recheck.DEFAULT_MAX_FETCHES)
    parser.add_argument("--force", nargs="*", default=[], help="set slugs to re-fetch regardless")
    parser.add_argument("--dry-run", action="store_true", help="discover and plan only")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    platforms = [site.get_platform(p) for p in args.platform] or site.PLATFORMS
    force = frozenset(f if ":" in f else f"{site.SITE}:{f}" for f in args.force)
    store = BronzeStore(LocalStorage(args.root))
    # 8-12 s between requests; robots.txt sets no crawl delay
    client = PoliteClient(allowed_hosts=hosts_of(site.BASE_URL))
    failed = []
    for platform in platforms:
        try:
            if args.dry_run:
                decisions, discovered = plan_run(
                    store, client, platform, force=force, max_fetches=args.max_fetches
                )
                todo = sum(d.to_fetch for d in decisions)
                print(f"{platform.platform}: {discovered} listed, {todo} to fetch")
                continue
            result = scrape(store, client, platform, force=force, max_fetches=args.max_fetches)
        except (site.DiscoveryError, BlockedError) as exc:
            logger.error("%s: %s", platform.platform, exc)
            failed.append(platform.platform)
            continue
        status = "committed" if result.committed else "NOT committed (quality failed)"
        print(f"{platform.platform} run {result.run.run_id}: {status}; {result.counts}")
        if not result.committed:
            failed.append(platform.platform)
    print(f"{client.requests_made} requests made")
    if failed:
        print(f"Failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
