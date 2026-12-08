import json
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from src import publish_graph as pg
from src.graph_contract import ContractError, content_hash
from src.storage import LocalStorage, NoCdn, S3Storage
from src.web_plays import plays_hash

SAMPLE = Path(__file__).parents[1] / "docs" / "contract" / "graph.v1.sample.json"
STATE = b'{"islands": []}'
PLAYS = {"0a": b"{}", "ff": b"{}"}


def make_graph(variant: int = 0, stamp: str = "20260101T000000Z") -> tuple[bytes, dict]:
    """A valid graph from the golden sample. ``variant`` changes the data (and so the sha8);
    ``stamp`` changes only the time part of the id. Returns (file bytes, manifest)."""
    payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
    payload["edges"][0]["weight"] += variant
    payload["playsHash"] = plays_hash(PLAYS)
    payload["graphVersion"] = f"{stamp}-{content_hash(payload)[:8]}"
    manifest = {"graphVersion": payload["graphVersion"], "silverRunId": "20261129T205917Z"}
    return json.dumps(payload, separators=(",", ":")).encode("utf-8"), manifest


@pytest.fixture
def env(tmp_path):
    """Fake buckets on disk and a CDN that records invalidations."""
    return {
        "public": LocalStorage(tmp_path / "public"),
        "private": LocalStorage(tmp_path / "private"),
        "cdn": NoCdn(),
    }


def do_publish(env, variant=0, stamp="20260101T000000Z", **kwargs):
    graph, manifest = make_graph(variant, stamp)
    return pg.publish(graph, STATE, manifest, plays=PLAYS, **env, **kwargs), graph, manifest


def test_first_publish_uploads_everything_and_moves_the_pointer(env):
    result, graph, manifest = do_publish(env)
    version = manifest["graphVersion"]
    public, private = env["public"], env["private"]

    assert (result.status, result.graph_version, result.previous) == ("published", version, None)
    assert public.get(pg.graph_key(version)) == graph
    assert pg.read_pointer(public) == pg.Pointer(version, pg.sha256(graph))
    assert json.loads(public.get(pg.POINTER_KEY))["url"] == f"{version}.json"  # relative
    assert private.get(pg.state_key(version, "layout_state.json")) == STATE
    stored_manifest = json.loads(private.get(pg.state_key(version, "manifest.json")))
    assert stored_manifest["sha256"] == pg.sha256(graph)
    assert stored_manifest["silverRunId"] == "20261129T205917Z"
    assert env["cdn"].invalidated == ["/graph/v1/latest.json"]


def test_cache_headers(env):
    _, _, manifest = do_publish(env)
    meta = env["public"].metadata
    assert meta[pg.graph_key(manifest["graphVersion"])]["cache_control"] == pg.CACHE_IMMUTABLE
    assert meta[pg.POINTER_KEY]["cache_control"] == pg.CACHE_POINTER


def test_identical_data_is_not_republished(env):
    first, _, _ = do_publish(env, stamp="20260101T000000Z")
    again, _, _ = do_publish(env, stamp="20260201T000000Z")  # later export, same data

    assert (again.status, again.graph_version) == ("unchanged", first.graph_version)
    assert pg.published_versions(env["public"]) == [first.graph_version]
    assert env["cdn"].invalidated == ["/graph/v1/latest.json"]  # only the first publish


def test_new_data_moves_the_pointer_and_keeps_the_old_file(env):
    first, _, _ = do_publish(env, variant=0, stamp="20260101T000000Z")
    second, _, _ = do_publish(env, variant=1, stamp="20260201T000000Z")

    assert second.previous == first.graph_version
    assert pg.read_pointer(env["public"]).graph_version == second.graph_version
    assert pg.published_versions(env["public"]) == [first.graph_version, second.graph_version]
    manifest = json.loads(env["private"].get(pg.state_key(second.graph_version, "manifest.json")))
    assert manifest["previousGraphVersion"] == first.graph_version


def test_invalid_graph_uploads_nothing(env):
    graph, manifest = make_graph()
    tampered = graph.replace(b'"weight":', b'"weight":1', 1)  # content no longer matches its id
    with pytest.raises(ContractError):
        pg.publish(tampered, STATE, manifest, plays=PLAYS, **env)
    assert env["public"].list() == [] and env["private"].list() == []


def test_mismatched_manifest_uploads_nothing(env):
    graph, _ = make_graph(variant=0)
    _, other_manifest = make_graph(variant=1)
    with pytest.raises(pg.PublishError, match="different exports"):
        pg.publish(graph, STATE, other_manifest, plays=PLAYS, **env)
    assert env["public"].list() == []


def test_corrupted_upload_stops_before_the_pointer(env, tmp_path):
    class CorruptingStorage(LocalStorage):
        """Stores what it is given but reads back something else (a corrupted upload)."""

        def get(self, key):
            data = super().get(key)
            return data + b" " if data is not None and key != pg.POINTER_KEY else data

    env["public"] = CorruptingStorage(tmp_path / "corrupt")
    with pytest.raises(pg.PublishError, match="read-back"):
        do_publish(env)
    assert pg.read_pointer(env["public"]) is None
    assert env["cdn"].invalidated == []


def test_retention_keeps_the_newest_and_never_the_live_or_previous(env):
    versions = [
        do_publish(env, variant=i, stamp=f"202601{i + 1:02d}T000000Z", keep=3)[0].graph_version
        for i in range(5)
    ]
    assert pg.published_versions(env["public"]) == versions[-3:]
    # Layout states and manifests are kept for every version.
    assert len(env["private"].list(pg.STATE_PREFIX)) == 2 * 5

    # Roll back to the oldest survivor, then publish twice: it stays protected while live/previous.
    pg.rollback(versions[2], **env)
    sixth = do_publish(env, variant=5, stamp="20260106T000000Z", keep=3)[0]
    assert versions[2] in pg.published_versions(env["public"])  # previous: protected
    assert sixth.previous == versions[2]


def test_rollback(env):
    first, _, _ = do_publish(env, variant=0, stamp="20260101T000000Z")
    do_publish(env, variant=1, stamp="20260201T000000Z")

    result = pg.rollback(first.graph_version, **env)
    assert pg.read_pointer(env["public"]).graph_version == first.graph_version
    assert result.status == "rolled back"
    assert env["cdn"].invalidated[-1] == "/graph/v1/latest.json"
    with pytest.raises(pg.PublishError, match="not in the public bucket"):
        pg.rollback("20250101T000000Z-00000000", **env)


def test_pull_state_downloads_the_live_state_and_backs_up_the_local_one(env, tmp_path):
    dest = tmp_path / "web" / "layout_state.json"
    assert pg.pull_state(public=env["public"], private=env["private"], dest=dest) is None
    assert not dest.exists()  # nothing published: local file untouched

    result, _, _ = do_publish(env)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b'{"local": true}')

    version = pg.pull_state(public=env["public"], private=env["private"], dest=dest)
    assert version == result.graph_version
    assert dest.read_bytes() == STATE
    assert dest.with_name("layout_state.json.bak").read_bytes() == b'{"local": true}'


def test_status(env):
    first, _, _ = do_publish(env, variant=0, stamp="20260101T000000Z")
    second, _, _ = do_publish(env, variant=1, stamp="20260201T000000Z")
    report = pg.status(public=env["public"], private=env["private"])
    assert report["live"] == second.graph_version
    assert [v["live"] for v in report["versions"]] == [False, True]
    assert all(v["hasState"] for v in report["versions"])


def test_publish_to_s3_end_to_end(monkeypatch):
    """The same flow on (moto's fake) S3, checking the real HTTP headers S3 would serve."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        s3 = boto3.client("s3", region_name="eu-west-2")
        for bucket in ("public", "private"):
            s3.create_bucket(
                Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": "eu-west-2"}
            )
        env = {
            "public": S3Storage("public", client=s3),
            "private": S3Storage("private", client=s3),
            "cdn": NoCdn(),
        }
        result, _, _ = do_publish(env)

        head = s3.head_object(Bucket="public", Key=pg.graph_key(result.graph_version))
        assert (head["ContentType"], head["CacheControl"]) == (
            "application/json",
            pg.CACHE_IMMUTABLE,
        )
        pointer = s3.head_object(Bucket="public", Key=pg.POINTER_KEY)
        assert pointer["CacheControl"] == pg.CACHE_POINTER


def test_failed_upload_leaves_latest_json_untouched(env):
    """Check that a corrupt run does not update the graph version and raises an error correctly"""
    # First, do normal publish
    _, _, manifest = do_publish(env)
    first_version = pg.read_pointer(env["public"]).graph_version  # read version form bucket

    # Create fail bucket
    class FailingStorage(LocalStorage):
        """put() fails for graph files, as if the network dropped during upload."""

        def put(self, key: str, data: bytes, **kwargs):
            # Fail if key not correct
            if key.startswith(pg.GRAPH_PREFIX) and key != pg.POINTER_KEY:
                raise OSError("upload-failure")
            return super().put(key, data, **kwargs)

    env["public"] = FailingStorage(env["public"].root)  # use root as failing path

    with pytest.raises(OSError, match="upload-failure"):
        do_publish(
            env, variant=1, stamp="20260201T000000Z"
        )  # PAss new variant through to change graph

    second_version = pg.read_pointer(env["public"]).graph_version
    assert first_version == second_version
    assert len(env["cdn"].invalidated) == 1


def test_s3_target_puts_public_files_on_r2_and_private_on_aws(monkeypatch):
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_DEFAULT_REGION": "eu-west-2",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    endpoint = "https://0123abcd.r2.cloudflarestorage.com"
    args = type("Args", (), {})()
    args.target, args.public_bucket, args.private_bucket = "s3", "graph", "private"
    args.r2_endpoint, args.r2_profile = endpoint, None

    public, private, cdn = pg.make_targets(args)

    assert public.client.meta.endpoint_url == endpoint
    assert "amazonaws.com" in private.client.meta.endpoint_url
    assert isinstance(cdn, NoCdn)
