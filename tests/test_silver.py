import json
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from src import silver
from src.silver_quality import QualityError

T0 = datetime(2026, 11, 29, 20, 45, tzinfo=UTC)
T1 = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


@pytest.fixture
def df():
    return pd.DataFrame(
        {
            "TrackName": ["Hyph Mngo", "Desafío"],
            "Artist": ["Joy Orbison", "Arca"],
            "Genre": [np.nan, "x"],
            "Number": [1.0, 1.0],
            "DJ": ["Ben UFO", "Björk"],
            "Date": ["2020-01-01", "2021-02-03"],
            "DJ0": ["Ben UFO", "Björk"],
            "Artist0": ["Joy Orbison", "Arca"],
        }
    )


def test_write_creates_run_with_manifest(tmp_path, df):
    raw = tmp_path / "raw.csv"
    raw.write_text("a,b\n1,2\n", encoding="utf-8")

    run, written = silver.write_silver_run(df, inputs=[raw], root=tmp_path, now=T0)

    assert written and run.run_id == "20261129T204500Z"
    assert run.path.name == "run=20261129T204500Z"
    pd.testing.assert_frame_equal(pd.read_parquet(run.data_path), df)
    manifest = json.loads((run.path / silver.MANIFEST_FILE).read_text(encoding="utf-8"))
    assert manifest["rows"] == 2
    assert manifest["contentSha256"] == silver.content_sha256(df)
    assert manifest["dataSha256"] == silver.file_sha256(run.data_path)
    assert manifest["inputs"] == [
        {
            "uri": raw.resolve().as_posix(),  # outside the project: absolute, forward slashes
            "bytes": raw.stat().st_size,
            "sha256": silver.file_sha256(raw),
        }
    ]
    assert not (run.path / f"{silver.MANIFEST_FILE}.tmp").exists()


def test_identical_data_reuses_latest_run(tmp_path, df):
    first, _ = silver.write_silver_run(df, inputs=[], root=tmp_path, now=T0)
    again, written = silver.write_silver_run(df.copy(), inputs=[], root=tmp_path, now=T1)

    assert not written and again.run_id == first.run_id
    assert len(silver.list_silver_runs(tmp_path)) == 1


def test_changed_data_writes_new_run(tmp_path, df):
    silver.write_silver_run(df, inputs=[], root=tmp_path, now=T0)
    changed = df.assign(Artist0=["Joy Orbison", "Arca (live)"])
    run, written = silver.write_silver_run(changed, inputs=[], root=tmp_path, now=T1)

    assert written and run.run_id == "20261130T090000Z"
    assert silver.latest_silver_run(tmp_path).run_id == run.run_id


def test_runs_without_manifest_are_ignored(tmp_path, df):
    committed, _ = silver.write_silver_run(df, inputs=[], root=tmp_path, now=T0)
    crashed = silver.table_dir(tmp_path) / "run=20261130T090000Z"
    crashed.mkdir()
    df.to_parquet(crashed / silver.DATA_FILE)  # data written, crash before the manifest

    assert silver.latest_silver_run(tmp_path).run_id == committed.run_id
    with pytest.raises(FileNotFoundError):
        silver.get_silver_run("20261130T090000Z", root=tmp_path)


def test_quality_results_are_in_the_manifest(tmp_path, df):
    first, _ = silver.write_silver_run(df, inputs=[], root=tmp_path, now=T0)
    assert first.manifest["quality"]["previousRunId"] is None
    assert all(c["passed"] for c in first.manifest["quality"]["checks"])

    second, _ = silver.write_silver_run(
        df.assign(TrackName=["Hyph Mngo", None]), inputs=[], root=tmp_path, now=T1
    )
    checks = {c["check"]: c for c in second.manifest["quality"]["checks"]}
    assert second.manifest["quality"]["previousRunId"] == first.run_id
    assert not checks["null_rate:TrackName"]["passed"]  # a warning: the run is still written


def test_critical_failure_writes_no_run(tmp_path, df):
    with pytest.raises(QualityError) as err:
        silver.write_silver_run(df.drop(columns="DJ"), inputs=[], root=tmp_path, now=T0)

    assert "required_columns" in str(err.value)
    assert silver.latest_silver_run(tmp_path) is None
    assert not silver.table_dir(tmp_path).exists()


def test_no_runs(tmp_path):
    assert silver.latest_silver_run(tmp_path) is None


def test_content_hash_sees_values_columns_and_types(df):
    base = silver.content_sha256(df)
    assert silver.content_sha256(df.copy()) == base
    assert silver.content_sha256(df.rename(columns={"DJ0": "DJ"})) != base
    assert silver.content_sha256(df.assign(Genre=["y", "x"])) != base


def test_local_inputs_are_recorded_relative_to_the_project(tmp_path):
    raw = tmp_path / "data" / "raw" / "sets.csv"
    raw.parent.mkdir(parents=True)
    raw.write_text("a\n1\n", encoding="utf-8")

    assert silver.describe_input(raw, project_root=tmp_path)["uri"] == "data/raw/sets.csv"


def test_remote_inputs_are_recorded_by_uri():
    assert silver.describe_input("s3://bucket/raw/sets.csv") == {"uri": "s3://bucket/raw/sets.csv"}


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("s3://bucket/raw/sets.csv", "s3://bucket/raw/sets.csv"),
        ("https://user:hunter2@example.com/raw/sets.csv", "https://example.com/raw/sets.csv"),
        ("https://token@example.com:8443/raw/sets.csv", "https://example.com:8443/raw/sets.csv"),
        (
            "https://b.s3.amazonaws.com/sets.csv?X-Amz-Signature=abc&X-Amz-Credential=k",
            "https://b.s3.amazonaws.com/sets.csv",
        ),
        ("https://example.com/sets.csv?api_key=abc#frag", "https://example.com/sets.csv"),
        ("file:///C:/data/sets.csv", "file:///C:/data/sets.csv"),
        ("bronze", "bronze"),
    ],
)
def test_uris_are_recorded_without_secrets(uri, expected):
    assert silver.redact_uri(uri) == expected
    assert silver.describe_input(uri) == {"uri": expected}


def test_unparseable_uris_are_not_recorded_verbatim():
    assert silver.redact_uri("https://[broken?token=abc") == "<unparseable uri>"
