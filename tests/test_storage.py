"""One set of tests, run against every Storage adapter: the local folder and S3 (faked by moto).
If both pass, code written against ``Storage`` behaves the same on either."""

import boto3
import pytest
from moto import mock_aws

from src.storage import LocalStorage, NoCdn, S3Storage, check_key, r2_client

BUCKET = "test-bucket"


@pytest.fixture
def fake_aws_credentials(monkeypatch):
    """Fake credentials, so a test can never reach a real AWS account (e.g. through a profile
    or a key in ~/.aws), even if moto were misconfigured."""
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": "eu-west-2",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)


@pytest.fixture
def s3_client(fake_aws_credentials):
    with mock_aws():
        client = boto3.client("s3", region_name="eu-west-2")
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "eu-west-2"}
        )
        yield client


@pytest.fixture(params=["local", "s3"])
def storage(request, tmp_path):
    if request.param == "local":
        return LocalStorage(tmp_path / "bucket")
    return S3Storage(BUCKET, client=request.getfixturevalue("s3_client"))


def put_json(storage, key, data: bytes):
    storage.put(key, data, content_type="application/json")


def test_put_then_get_returns_the_same_bytes(storage):
    data = '{"artist":"Björk"}'.encode()
    put_json(storage, "graph/v1/a.json", data)
    assert storage.get("graph/v1/a.json") == data


def test_get_missing_key_is_none(storage):
    assert storage.get("graph/v1/missing.json") is None


def test_put_replaces(storage):
    put_json(storage, "graph/v1/latest.json", b"old")
    put_json(storage, "graph/v1/latest.json", b"new")
    assert storage.get("graph/v1/latest.json") == b"new"


def test_list_by_prefix_sorted(storage):
    for key in ["graph/v1/b.json", "graph/v1/a.json", "web-state/x/m.json", "graph/v10/c.json"]:
        put_json(storage, key, b"{}")
    assert storage.list("graph/v1/") == ["graph/v1/a.json", "graph/v1/b.json"]
    assert storage.list() == [
        "graph/v1/a.json",
        "graph/v1/b.json",
        "graph/v10/c.json",
        "web-state/x/m.json",
    ]
    assert storage.list("nothing/") == []


def test_delete_is_idempotent(storage):
    put_json(storage, "graph/v1/a.json", b"{}")
    storage.delete("graph/v1/a.json")
    storage.delete("graph/v1/a.json")  # already gone: no error
    assert storage.get("graph/v1/a.json") is None
    assert storage.list("graph/") == []


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/abs.json",
        "a//b.json",
        "../escape.json",
        "a\\b.json",
        "C:/escape.json",  # a drive: on Windows ``root / key`` would leave the root
        "C:escape.json",  # drive-relative
        "a/C:/escape.json",
        "a/b.json:stream",  # a hidden NTFS alternate data stream
        "a/b?.json",
        'a/b".json',
        "a/b\x00.json",
    ],
)
def test_invalid_keys_are_rejected(storage, key):
    with pytest.raises(ValueError):
        put_json(storage, key, b"{}")
    with pytest.raises(ValueError):
        check_key(key)


def test_s3_sets_content_type_and_cache_control(s3_client):
    storage = S3Storage(BUCKET, client=s3_client)
    storage.put(
        "graph/v1/a.json",
        b"{}",
        content_type="application/json",
        cache_control="max-age=60",
    )
    head = s3_client.head_object(Bucket=BUCKET, Key="graph/v1/a.json")
    assert (head["ContentType"], head["CacheControl"]) == ("application/json", "max-age=60")


def test_local_keeps_metadata_for_tests(tmp_path):
    storage = LocalStorage(tmp_path)
    storage.put("a.json", b"{}", content_type="application/json", cache_control="max-age=60")
    assert storage.metadata["a.json"]["cache_control"] == "max-age=60"
    assert not list(tmp_path.glob("*.tmp"))  # the temp file was renamed away


def test_r2_client_targets_the_r2_endpoint(fake_aws_credentials):
    endpoint = "https://0123abcd.r2.cloudflarestorage.com"
    client = r2_client(endpoint)
    assert client.meta.endpoint_url == endpoint
    assert client.meta.region_name == "auto"
    assert client.meta.config.request_checksum_calculation == "when_required"


def test_no_cdn_records_paths():
    cdn = NoCdn()
    cdn.invalidate(["/graph/v1/latest.json"])
    assert cdn.invalidated == ["/graph/v1/latest.json"]
