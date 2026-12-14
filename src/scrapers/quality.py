"""Bronze data-quality checks (docs/web_scraper_design.md, bronze contract part 7).

``critical`` failures stop the run before the commit; ``warning`` and ``info`` are recorded in
``quality.json`` and summarised in the manifest. Rate checks only become critical with enough
attempts (``MIN_ATTEMPTS``), so one failed page in a run of three doesn't block the commit.
"""

from __future__ import annotations

from collections import Counter

from src.scrapers.models import FetchLogRow, ParsedSet

MIN_ATTEMPTS = 10
FETCH_OK_RATE = 0.90
PARSE_OK_RATE = 0.95
MISSING_DATE_RATE = 0.02
# A full listing may shrink a little (sets removed); more than this suggests a broken listing.
DISCOVERY_DROP = 0.05


def _check(name: str, level: str, passed: bool, detail: str) -> dict:
    return {"name": name, "level": level, "passed": bool(passed), "detail": detail}


def _rate_level(attempts: int) -> str:
    return "critical" if attempts >= MIN_ATTEMPTS else "warning"


def check_keys(parsed: list[ParsedSet]) -> list[str]:
    """Contract part 4: unique set ids, unique and gapless positions, foreign keys."""
    problems = []
    ids = Counter(p.set_row.set_id for p in parsed)
    problems += [f"duplicate set_id {s}" for s, n in ids.items() if n > 1]
    for p in parsed:
        sid = p.set_row.set_id
        positions = [t.track_position for t in p.tracks]
        if positions != list(range(1, len(positions) + 1)):
            problems.append(f"{sid}: positions not 1..N")
        if any(t.set_id != sid for t in p.tracks) or any(lk.set_id != sid for lk in p.links):
            problems.append(f"{sid}: rows with a foreign set_id")
        if p.set_row.track_count != len(p.tracks):
            problems.append(f"{sid}: track_count differs from its rows")
    return problems


def run_checks(
    *,
    mode: str,
    discovered: int | None,
    fetch_log: list[FetchLogRow],
    parsed: list[ParsedSet],
    aborted: str | None = None,
    discovery_stop: str | None = None,
    limit_reached: str | None = None,
    previous_discovered: int | None = None,
    previous_hashes: dict[str, str] | None = None,
) -> dict:
    """``previous_discovered``: the set count of the last committed full listing
    (``end_of_listing``); ``previous_hashes``: the newest committed ``tracklist_hash`` per set.
    Both optional: without them the checks against earlier runs are left out."""
    checks = [_check("run_completed", "critical", aborted is None, aborted or "ok")]
    # Stopping at the site's access limit is expected behaviour, not a broken run: the pages
    # fetched before it are kept (a warning, and the state machine alerts on it).
    if limit_reached is not None:
        checks.append(_check("site_limit_reached", "warning", False, limit_reached))
    complete = discovery_stop is None or discovery_stop in (
        "end_of_listing",
        "count_reached",
        "known_sets",
        "saved_index",
    )
    if discovery_stop is not None:
        checks.append(_check("discovery_complete", "warning", complete, discovery_stop))
    # An empty listing is only a failure when the site answered in full (e.g. markup changed);
    # when it refused (access limit), the run still works through the backlog.
    if discovered is not None and complete:
        checks.append(
            _check("discovery_found_sets", "critical", discovered > 0, f"{discovered} sets")
        )

    # Compared only between full listings: a partial walk finds fewer sets by design.
    if discovery_stop == "end_of_listing" and previous_discovered and discovered is not None:
        checks.append(
            _check(
                "discovery_count_drop",
                "warning",
                discovered >= previous_discovered * (1 - DISCOVERY_DROP),
                f"{discovered} sets vs {previous_discovered} in the last full listing",
            )
        )

    # "limited" = the site's quota answer, not a failed page; it ends the run (see http.py).
    attempts = [f for f in fetch_log if f.outcome not in ("cache", "limited")]
    if attempts:
        ok = sum(f.outcome == "ok" for f in attempts)
        outcomes = dict(Counter(f.outcome for f in attempts))
        checks.append(
            _check(
                "fetch_success_rate",
                _rate_level(len(attempts)),
                ok / len(attempts) >= FETCH_OK_RATE,
                f"{ok}/{len(attempts)} ok; {outcomes}",
            )
        )

    if parsed:
        with_tracks = sum(p.set_row.track_count > 0 for p in parsed)
        checks.append(
            _check(
                "pages_parse",
                _rate_level(len(parsed)),
                with_tracks / len(parsed) >= PARSE_OK_RATE,
                f"{with_tracks}/{len(parsed)} pages gave tracks",
            )
        )
        no_date = sum(p.set_row.set_date is None for p in parsed)
        checks.append(
            _check(
                "missing_dates",
                "warning",
                no_date / len(parsed) <= MISSING_DATE_RATE,
                f"{no_date}/{len(parsed)} sets without a date",
            )
        )
        tracks = [t for p in parsed for t in p.tracks]
        status = Counter(t.id_status for t in tracks)
        checks.append(_check("unidentified_tracks", "info", True, f"{dict(status)}"))
        if previous_hashes is not None:
            again = [p for p in parsed if p.set_row.set_id in previous_hashes]
            same = sum(p.set_row.tracklist_hash == previous_hashes[p.set_row.set_id] for p in again)
            checks.append(
                _check(
                    "unchanged_refetches",
                    "info",
                    True,
                    f"{same}/{len(again)} re-fetched sets unchanged; "
                    f"{len(parsed) - len(again)} new",
                )
            )
        warned = Counter(w for p in parsed for w in p.set_row.parse_warnings)
        checks.append(_check("parse_warnings", "info", True, f"{dict(warned)}"))

    problems = check_keys(parsed)
    checks.append(
        _check("keys_and_positions", "critical", not problems, "; ".join(problems[:10]) or "ok")
    )

    failed_critical = [c for c in checks if c["level"] == "critical" and not c["passed"]]
    warnings = sum(c["level"] == "warning" and not c["passed"] for c in checks)
    return {
        "mode": mode,
        "status": "fail" if failed_critical else "pass",
        "warnings": warnings,
        "checks": checks,
    }
