"""The orchestrator only sequences steps: check the order, the flags passed on, and that it
stops at the first failure. Each step has its own tests."""

import pytest

from src import refresh_web_graph as refresh


@pytest.fixture
def calls(monkeypatch):
    """Replace every step with a recorder; ``outcomes`` lets a test make a step fail."""
    log: list[tuple] = []
    clean_args: list[tuple] = []
    outcomes = {"clean": True, "pull-state": 0, "export": 0, "publish": 0, "clean_args": clean_args}

    def fake_clean(src, s3=None):
        log.append(("clean",))
        clean_args.append((src, s3))
        return outcomes["clean"]

    monkeypatch.setattr(refresh, "clean_step", fake_clean)
    monkeypatch.setattr(
        refresh.export_web_graph,
        "main",
        lambda argv: log.append(("export", *argv)) or outcomes["export"],
    )
    monkeypatch.setattr(
        refresh.publish_graph,
        "main",
        lambda argv: log.append((argv[-1], argv[1])) or outcomes[argv[-1]],
    )
    return log, outcomes


def test_runs_every_step_in_order(calls):
    log, _ = calls
    assert refresh.main([]) == 0
    assert log == [("clean",), ("export",), ("publish", "local")]


def test_s3_pulls_state_before_exporting(calls):
    log, _ = calls
    assert refresh.main(["--target", "s3", "--skip-clean", "--fresh-communities"]) == 0
    assert log == [("pull-state", "s3"), ("export", "--fresh-communities"), ("publish", "s3")]


@pytest.mark.parametrize(
    ("failing", "outcome", "expected_log"),
    [
        ("clean", False, [("clean",)]),
        ("export", 1, [("clean",), ("export",)]),
        ("publish", 1, [("clean",), ("export",), ("publish", "local")]),
    ],
)
def test_stops_at_the_first_failure(calls, failing, outcome, expected_log):
    log, outcomes = calls
    outcomes[failing] = outcome
    assert refresh.main([]) == 1
    assert log == expected_log


def test_no_publish(calls):
    log, _ = calls
    assert refresh.main(["--skip-clean", "--no-publish"]) == 0
    assert log == [("export",)]


def test_bronze_needs_write_silver(calls):
    log, _ = calls
    with pytest.raises(SystemExit):
        refresh.main(["--raw-source", "bronze"])
    assert log == []


def test_s3_needs_bronze(calls):
    log, _ = calls
    with pytest.raises(SystemExit):
        refresh.main(["--s3", "some-bucket"])
    assert log == []


def test_bronze_from_s3_reaches_the_clean_step(calls):
    log, outcomes = calls
    argv = ["--raw-source", "bronze", "--write-silver", "--s3", "some-bucket", "--no-publish"]
    assert refresh.main(argv) == 0
    assert outcomes["clean_args"] == [("bronze", "some-bucket")]
    assert log == [("clean",), ("export",)]


def test_skip_clean_does_not_need_write_silver(calls):
    log, _ = calls
    assert refresh.main(["--raw-source", "bronze", "--skip-clean", "--no-publish"]) == 0
    assert log == [("export",)]


def test_legacy_input_is_loaded_as_before(monkeypatch):
    monkeypatch.setattr(refresh, "load_raw_tracklists", lambda src: f"rows from {src}")
    assert refresh.load_clean_input("legacy.csv") == ("rows from legacy.csv", None, ["legacy.csv"])


def test_bronze_input_is_loaded_like_the_check_and_parsed(monkeypatch):
    seen = {}

    def fake_sources(sources, root=None, *, storage=None):
        seen["storage"] = storage
        return "raw rows", ["bronze manifest"]

    monkeypatch.setattr(refresh, "load_bronze_sources", fake_sources)
    monkeypatch.setattr(refresh, "load_no_split_names", lambda: ["Name"])
    monkeypatch.setattr(
        "src.scrapers.track_parser.parse_bronze_set_lists",
        lambda raw, names: f"parsed {raw} {names}",
    )
    assert refresh.load_clean_input("bronze") == (
        "raw rows",
        "parsed raw rows ['Name']",
        ["bronze manifest"],
    )
    assert seen["storage"] is None  # local bronze unless --s3


def test_silver_only_stops_after_the_silver_run(calls):
    log, _ = calls
    assert refresh.main(["--silver-only"]) == 0
    assert log == [("clean",)]


def test_silver_only_needs_something_to_clean(calls):
    log, _ = calls
    with pytest.raises(SystemExit):
        refresh.main(["--silver-only", "--skip-clean"])
    assert log == []


def test_bronze_clean_step_also_writes_the_sets_table(monkeypatch):
    calls = []
    monkeypatch.setattr(
        refresh, "load_clean_input", lambda src, bucket: ("raw", "parsed", ["bronze manifest"])
    )
    monkeypatch.setattr(refresh, "clean_data", lambda raw, **kw: "tracks")
    run = type("Run", (), {"run_id": "r", "manifest": {}})()
    monkeypatch.setattr(refresh, "write_silver_run", lambda df, inputs: (run, True))

    def fake_sets(tracks, inputs, storage=None):
        calls.append((tracks, inputs, type(storage).__name__))
        return run, True

    monkeypatch.setattr(refresh, "write_sets_run", fake_sets)
    assert refresh.clean_step("bronze", "some-bucket")
    assert calls == [("tracks", ["bronze manifest"], "S3Storage")]
    calls.clear()
    assert refresh.clean_step("legacy.csv")
    assert calls == []  # the legacy CSV has no set details


def test_a_bad_sets_table_stops_the_run(monkeypatch):
    from src.silver_quality import QualityError, _result

    monkeypatch.setattr(refresh, "load_clean_input", lambda src, bucket: ("raw", None, []))
    monkeypatch.setattr(refresh, "clean_data", lambda raw, **kw: "tracks")
    run = type("Run", (), {"run_id": "r", "manifest": {}})()
    monkeypatch.setattr(refresh, "write_silver_run", lambda df, inputs: (run, True))

    def failing(*a, **kw):
        raise QualityError([_result("dj_not_null", "critical", False, 3, 0)])

    monkeypatch.setattr(refresh, "write_sets_run", failing)
    assert refresh.clean_step("bronze") is False
