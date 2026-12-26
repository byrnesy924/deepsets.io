"""Weekly ryser.id run: discover -> plan -> fetch -> parse -> quality -> commit, per platform.

    uv run python -m src.scrapers.ryser_run --dry-run                 # plan every platform
    uv run python -m src.scrapers.ryser_run                           # the weekly run
    uv run python -m src.scrapers.ryser_run --platform HOR --full     # backfill one platform

Weekly is enough: ryser.id's search returns the newest 50 sets per query, and none of these
channels posts more than that in a week. Output goes to the same bronze layout as the
1001tracklists scraper (``data/raw/bronze/``, gitignored; on AWS the private bucket). See
``src/scrapers/sites/ryser.py`` for the terms this follows.

This mirrors ``src/scrapers/cli.py`` (``scrape`` and ``write_run``) with the ryser.id adapter,
because ``cli.py`` is hard-wired to 1001tracklists. Fold it in once ``cli.py`` picks the adapter
by ``platform.site``.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from src.scrapers import recheck
from src.scrapers.bronze_store import QUALITY, BronzeStore, RunRef, compact_ts
from src.scrapers.http import BlockedError
from src.scrapers.models import BRONZE_SCHEMA_VERSION, FetchLogRow, ParsedSet, Platform
from src.scrapers.quality import run_checks
from src.scrapers.sites import ryser as site
from src.storage import LocalStorage
from src.utils.data_loading import PATHS

logger = logging.getLogger(__name__)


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
    now=_now,
) -> RunResult:
    """Write a run's tables and quality report; commit it only if no critical check failed."""
    quality = run_checks(mode=mode, discovered=discovered, fetch_log=fetch_log, parsed=parsed)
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
    full: bool = False,
    max_fetches: int = recheck.DEFAULT_MAX_FETCHES,
    now=_now,
) -> tuple[list[recheck.Decision], int]:
    current = store.current_view(platform.site, platform.platform)["sets"]
    history = store.all_rows(platform.site, platform.platform, "sets")
    stored = recheck.stored_sets(history, current)
    entries = site.discover(client, platform, known_ids=set(stored), full=full)
    decisions = recheck.plan(entries, stored, now(), max_fetches=max_fetches)
    return decisions, len(entries)


def scrape(
    store: BronzeStore,
    client,
    platform: Platform,
    *,
    full: bool = False,
    max_fetches: int = recheck.DEFAULT_MAX_FETCHES,
    now=_now,
) -> RunResult:
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    decisions, discovered = plan_run(
        store, client, platform, full=full, max_fetches=max_fetches, now=now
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
    for i, decision in enumerate(todo, start=1):
        ref = decision.ref
        url = site.fetch_url(ref)
        try:
            result = client.get(url)
        except BlockedError as exc:
            logger.error("Stopping: %s", exc)
            fetch_log.append(FetchLogRow(ref.set_id, url, now(), 403, "blocked", None, None, None))
            break
        key = sha = size = None
        if result.ok:
            # Raw API payload, stored unchanged next to the 1001tracklists pages (same key
            # layout; the content is JSON).
            key = store.put_html(ref.site, ref.site_set_id, result.fetched_at, result.body)
            sha, size = hashlib.sha256(result.body).hexdigest(), len(result.body)
            parsed.append(
                site.parse(
                    result.body.decode("utf-8"),
                    ref,
                    source_html_key=key,
                    fetched_at=result.fetched_at,
                    parsed_at=now(),
                )
            )
        fetch_log.append(
            FetchLogRow(
                ref.set_id,
                url,
                result.fetched_at,
                result.http_status,
                result.outcome,
                key,
                sha,
                size,
            )
        )
        logger.info("[%d/%d] %s %s (%s)", i, len(todo), result.outcome, ref.set_id, decision.reason)

    return write_run(
        store,
        run,
        mode="full" if full else "incremental",
        started_at=started_at,
        parsed=parsed,
        fetch_log=fetch_log,
        index_rows=[d.index_row(started_at) for d in decisions],
        discovered=discovered,
        now=now,
    )


def reparse(store: BronzeStore, platform: Platform, *, now=_now) -> RunResult:
    """Parse every set's newest stored payload with the current parser (no requests)."""
    started_at = now()
    run = RunRef(platform.site, platform.platform, compact_ts(started_at))
    current = store.current_view(platform.site, platform.platform)["sets"]
    parsed = []
    for row in current.itertuples(index=False):
        key = store.html_keys(row.site, row.site_set_id)[-1]
        parsed.append(
            site.parse(
                store.read_html(key),
                site.set_ref_from_url(row.set_url, row.platform),
                source_html_key=key,
                # The stored value, not the key's: the key is truncated to the second, which
                # would make the re-parse look older than the fetch it re-parses.
                fetched_at=pd.Timestamp(row.fetched_at).to_pydatetime(),
                parsed_at=now(),
            )
        )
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--platform",
        nargs="*",
        default=[],
        help=f"default: all ({', '.join(p.platform for p in site.PLATFORMS)})",
    )
    parser.add_argument("--root", type=Path, default=PATHS.raw.dir, help="bronze root folder")
    parser.add_argument("--full", action="store_true", help="run every backfill query")
    parser.add_argument("--max-fetches", type=int, default=recheck.DEFAULT_MAX_FETCHES)
    parser.add_argument("--dry-run", action="store_true", help="discover and plan only")
    parser.add_argument(
        "--reparse", action="store_true", help="re-parse stored payloads (no requests)"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    platforms = [site.get_platform(p) for p in args.platform] or site.PLATFORMS
    store = BronzeStore(LocalStorage(args.root))
    client = site.RyserClient()
    failed = []
    for platform in platforms:
        try:
            if args.reparse:
                result = reparse(store, platform)
                status = "committed" if result.committed else "NOT committed (quality failed)"
                print(f"{platform.platform} reparse {result.run.run_id}: {status}")
                failed += [] if result.committed else [platform.platform]
                continue
            if args.dry_run:
                decisions, discovered = plan_run(
                    store, client, platform, full=args.full, max_fetches=args.max_fetches
                )
                todo = sum(d.to_fetch for d in decisions)
                print(f"{platform.platform}: {discovered} listed, {todo} to fetch")
                continue
            result = scrape(store, client, platform, full=args.full, max_fetches=args.max_fetches)
        except (site.DiscoveryError, BlockedError) as exc:
            logger.error("%s: %s", platform.platform, exc)
            failed.append(platform.platform)
            continue
        status = "committed" if result.committed else "NOT committed (quality failed)"
        print(f"{platform.platform} run {result.run.run_id}: {status}; {result.counts}")
        if not result.committed:
            failed.append(platform.platform)
    if failed:
        print(f"Failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
