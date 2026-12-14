"""Data-quality checks on the cleaned set-list table, run before a silver run is written.

Two severities:
- ``critical``: the data is broken (a scraper failed, a column vanished). No silver run is
  written, so nothing downstream (the web graph) ever sees it.
- ``warn``: the run is written; the result is recorded in its manifest and printed.

Thresholds were chosen from the real data on 2026-11-29 (14,212 rows, 767 sets): each leaves
headroom over today's value. See docs/backend_build_plan.md, step 1.3b.
"""

import pandas as pd

REQUIRED_COLUMNS = ("DJ", "DJ0", "Date", "Number", "TrackName", "Artist", "Artist0")
NOT_NULL_COLUMNS = ("DJ", "DJ0", "Date", "Number")
TRACK_KEY = ("DJ", "Date", "Number")  # one track slot in one set; platform joins it later

ROW_DROP_CRITICAL = 0.50  # rows fell by more than half vs. the previous run: a scraper broke
ROW_CHANGE_WARN = 0.20
ARTIST0_NULL_CRITICAL = 0.01  # today 0.2%
TRACKNAME_NULL_WARN = 0.05  # today 2.6% (unidentified "ID" tracks are normal)
MAX_LISTED = 5  # duplicate sets listed in the detail
# Bronze input marks unreleased tracks ("ID - ID", "Artist - ID") in id_status. Those rows are
# kept in silver (a track was played but not identified; shown as "ID - ID", never a node), so
# their missing artist / title doesn't count against the null-rate checks.
UNIDENTIFIED_STATUSES = ("full_id", "partial_id")


def _unidentified(df: pd.DataFrame) -> pd.Series:
    """Rows the scraper marked as unreleased IDs (all False for the legacy CSV input)."""
    if "id_status" not in df.columns:
        return pd.Series(False, index=df.index)
    return df["id_status"].isin(UNIDENTIFIED_STATUSES)


class QualityError(Exception):
    """A critical check failed; ``results`` holds every check's outcome."""

    def __init__(self, results: list[dict]):
        self.results = results
        failed = [r["check"] for r in results if r["severity"] == "critical" and not r["passed"]]
        super().__init__(f"Silver quality: critical checks failed: {', '.join(failed)}")


def _result(check, severity, passed, value, threshold=None, detail=None) -> dict:
    out = {"check": check, "severity": severity, "passed": bool(passed), "value": value}
    if threshold is not None:
        out["threshold"] = threshold
    if detail:
        out["detail"] = detail
    return out


def check_quality(df: pd.DataFrame, previous_rows: int | None = None) -> list[dict]:
    """Run every check; returns one result per check (never raises)."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    results = [_result("required_columns", "critical", not missing, missing)]
    if missing:
        return results  # the other checks need these columns

    rows = len(df)
    results.append(_result("not_empty", "critical", rows > 0, rows))
    if rows == 0:
        return results

    if previous_rows:
        change = round(rows / previous_rows - 1, 4)
        results.append(
            _result(
                "row_count_drop",
                "critical",
                change >= -ROW_DROP_CRITICAL,
                change,
                -ROW_DROP_CRITICAL,
                f"{previous_rows} -> {rows} rows",
            )
        )
        results.append(
            _result(
                "row_count_change",
                "warn",
                abs(change) <= ROW_CHANGE_WARN,
                change,
                ROW_CHANGE_WARN,
                f"{previous_rows} -> {rows} rows",
            )
        )

    for col in NOT_NULL_COLUMNS:
        nulls = int(df[col].isna().sum())
        results.append(_result(f"not_null:{col}", "critical", nulls == 0, nulls, 0))

    bad_dates = int(pd.to_datetime(df["Date"], format="%Y-%m-%d", errors="coerce").isna().sum())
    results.append(_result("date_iso", "critical", bad_dates == 0, bad_dates, 0))

    number = pd.to_numeric(df["Number"], errors="coerce")
    bad_numbers = int((number.isna() | (number < 1)).sum())
    results.append(_result("number_positive", "critical", bad_numbers == 0, bad_numbers, 0))

    # Null rates count only unexplained gaps: rows marked as unreleased IDs are expected.
    is_id = _unidentified(df)
    id_detail = f"{int(is_id.sum())} unreleased-ID rows not counted" if is_id.any() else None
    artist0_null = round(float((df["Artist0"].isna() & ~is_id).mean()), 4)
    results.append(
        _result(
            "null_rate:Artist0",
            "critical",
            artist0_null <= ARTIST0_NULL_CRITICAL,
            artist0_null,
            ARTIST0_NULL_CRITICAL,
            id_detail,
        )
    )
    track_null = round(float((df["TrackName"].isna() & ~is_id).mean()), 4)
    results.append(
        _result(
            "null_rate:TrackName",
            "warn",
            track_null <= TRACKNAME_NULL_WARN,
            track_null,
            TRACKNAME_NULL_WARN,
            id_detail,
        )
    )

    dup_mask = df.duplicated(list(TRACK_KEY), keep="first")
    dups = int(dup_mask.sum())
    detail = None
    if dups:
        sets = df.loc[dup_mask].groupby(["DJ", "Date"]).size().sort_values(ascending=False)
        listed = [f"{dj} {date} ({n} rows)" for (dj, date), n in sets.head(MAX_LISTED).items()]
        more = f" and {len(sets) - MAX_LISTED} more" if len(sets) > MAX_LISTED else ""
        detail = "; ".join(listed) + more
    results.append(_result("duplicate_tracks", "warn", dups == 0, dups, 0, detail))
    return results


def has_critical_failure(results: list[dict]) -> bool:
    return any(r["severity"] == "critical" and not r["passed"] for r in results)


def format_failures(results: list[dict]) -> str:
    """One line per failed check (critical first), for the console."""
    failed = sorted(
        (r for r in results if not r["passed"]), key=lambda r: r["severity"] != "critical"
    )
    return "\n".join(
        f"  {r['severity'].upper()} {r['check']}: {r['value']}"
        + (f" (threshold {r['threshold']})" if "threshold" in r else "")
        + (f" - {r['detail']}" if "detail" in r else "")
        for r in failed
    )
