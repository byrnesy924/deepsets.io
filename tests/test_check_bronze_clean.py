"""The bronze check-only run's silver comparison (src/check_bronze_clean.py)."""

import pandas as pd

from src.check_bronze_clean import compare_with_silver


def _rows(dj, date, artists):
    return pd.DataFrame({"DJ": dj, "Date": date, "Artist0": artists})


def test_compare_with_silver_matches_sets_on_dj_and_date():
    bronze = pd.concat(
        [_rows("A", "2024-01-01", ["X", "Y", None]), _rows("B", "2025-01-01", ["Z"])]
    )
    silver = pd.concat([_rows("A", "2024-01-01", ["x", "Y"]), _rows("C", "2020-01-01", ["Q"])])
    report = compare_with_silver(bronze, silver)
    assert report["sets_in_both"] == 1 and report["sets_only_in_bronze"] == 1
    assert report["rows_bronze_vs_silver"] == "3 vs 2"
    assert report["sets_with_more_rows_in_bronze"] == 1
    assert report["artist_overlap_median"] == 1.0  # case-insensitive


def test_compare_with_silver_without_overlap():
    assert compare_with_silver(_rows("A", "d", ["X"]), _rows("B", "d", ["X"])) == {
        "sets_in_both": 0
    }
