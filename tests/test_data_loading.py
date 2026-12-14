import pandas as pd
import pytest

from src.utils.data_loading import load_raw_tracklists


@pytest.fixture
def raw_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "TrackName": ["A - Song"],
            "Artist": ["A"],
            "Genre": ["House"],
            "Number": [1],
            "DJ": ["Dj"],
            "Date": ["2020-01-01"],
        }
    )


def test_loads_csv(tmp_path, raw_df):
    path = tmp_path / "sets.csv"
    raw_df.to_csv(path, index=False)
    pd.testing.assert_frame_equal(load_raw_tracklists(path), raw_df)


def test_loads_parquet_from_string_uri(tmp_path, raw_df):
    path = tmp_path / "sets.parquet"
    raw_df.to_parquet(path, index=False)
    pd.testing.assert_frame_equal(load_raw_tracklists(str(path)), raw_df)


def test_missing_local_file_points_to_scraper(tmp_path):
    with pytest.raises(FileNotFoundError, match=r"src.scrapers.cli run"):
        load_raw_tracklists(tmp_path / "missing.csv")
