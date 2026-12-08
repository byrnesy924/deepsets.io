import pandas as pd
import pytest

from src import silver_quality as sq


def _set(dj, date, n_tracks, missing_artist=0, missing_track=0):
    return [
        {
            "DJ": dj,
            "DJ0": dj,
            "Date": date,
            "Number": float(i + 1),
            "TrackName": None if i < missing_track else f"Track {i}",
            "Artist": "A",
            "Artist0": None if i < missing_artist else "A",
        }
        for i in range(n_tracks)
    ]


@pytest.fixture
def df():
    """200 rows: 10 sets of 20 tracks, all healthy."""
    rows = [r for s in range(10) for r in _set(f"DJ {s}", f"2020-01-{s + 1:02d}", 20)]
    return pd.DataFrame(rows)


def by_name(results):
    return {r["check"]: r for r in results}


def test_healthy_data_passes_everything(df):
    results = sq.check_quality(df, previous_rows=len(df))
    assert all(r["passed"] for r in results), sq.format_failures(results)
    assert not sq.has_critical_failure(results)


def test_missing_column_is_critical_and_stops_early(df):
    results = sq.check_quality(df.drop(columns="Artist0"))
    assert results == [
        {"check": "required_columns", "severity": "critical", "passed": False, "value": ["Artist0"]}
    ]


def test_empty_table_is_critical(df):
    assert sq.has_critical_failure(sq.check_quality(df.iloc[0:0]))


@pytest.mark.parametrize(
    ("previous", "drop_passes", "change_passes"),
    [(200, True, True), (230, True, True), (300, True, False), (500, False, False)],
)
def test_row_count_vs_previous_run(df, previous, drop_passes, change_passes):
    checks = by_name(sq.check_quality(df, previous_rows=previous))  # 200 rows now
    assert checks["row_count_drop"]["passed"] is drop_passes  # > 50% drop: critical
    assert checks["row_count_change"]["passed"] is change_passes  # > 20% change: warn


def test_nulls_and_bad_values_in_key_columns_are_critical(df):
    broken = df.copy()
    broken.loc[0, "DJ"] = None
    broken.loc[1, "Date"] = "15/09/2018"
    broken.loc[2, "Number"] = 0
    checks = by_name(sq.check_quality(broken))
    assert not checks["not_null:DJ"]["passed"]
    assert checks["date_iso"]["value"] == 1
    assert checks["number_positive"]["value"] == 1


def test_artist0_null_rate_threshold(df):
    rows = [r for s in range(9) for r in _set(f"DJ {s}", f"2020-01-{s + 1:02d}", 20)]
    ok = pd.DataFrame(rows + _set("X", "2020-02-01", 20, missing_artist=2))  # 1.0%
    bad = pd.DataFrame(rows + _set("X", "2020-02-01", 20, missing_artist=3))  # 1.5%
    assert by_name(sq.check_quality(ok))["null_rate:Artist0"]["passed"]
    assert sq.has_critical_failure(sq.check_quality(bad))


def test_unreleased_id_rows_do_not_count_as_missing_artists(df):
    rows = [r for s in range(9) for r in _set(f"DJ {s}", f"2020-01-{s + 1:02d}", 20)]
    bad = pd.DataFrame(rows + _set("X", "2020-02-01", 20, missing_artist=10))  # 5%
    bad["id_status"] = "identified"
    ids = bad.copy()
    ids.loc[ids["Artist0"].isna(), "id_status"] = "full_id"  # "ID - ID": kept, not a gap
    assert sq.has_critical_failure(sq.check_quality(bad))
    check = by_name(sq.check_quality(ids))["null_rate:Artist0"]
    assert check["passed"] and check["value"] == 0
    assert check["detail"] == "10 unreleased-ID rows not counted"


def test_track_name_nulls_only_warn(df):
    rows = [r for s in range(9) for r in _set(f"DJ {s}", f"2020-01-{s + 1:02d}", 20)]
    many_ids = pd.DataFrame(rows + _set("X", "2020-02-01", 20, missing_track=12))  # 6%
    results = sq.check_quality(many_ids)
    assert not by_name(results)["null_rate:TrackName"]["passed"]
    assert not sq.has_critical_failure(results)


def test_duplicate_tracks_warn_and_list_the_sets(df):
    loods_twice = pd.concat([df, pd.DataFrame(_set("Loods", "2018-09-15", 3) * 2)])
    results = sq.check_quality(loods_twice)
    dup = by_name(results)["duplicate_tracks"]
    assert (dup["passed"], dup["value"], dup["severity"]) == (False, 3, "warn")
    assert dup["detail"] == "Loods 2018-09-15 (3 rows)"
    assert "WARN duplicate_tracks: 3 (threshold 0) - Loods" in sq.format_failures(results)
