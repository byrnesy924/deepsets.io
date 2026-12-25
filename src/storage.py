"""Object storage behind one small interface (ports and adapters).

``Storage`` is the port: what the publish logic needs from "a bucket". ``LocalStorage`` (a
folder, for development and tests) and ``S3Storage`` (a real bucket) are the adapters; both pass
the same tests (``tests/test_storage.py``), so code written against the port behaves the same on
either. ``Cdn`` is the same idea for cache invalidation.

S3 has no folders: a bucket maps **keys** (strings like ``graph/v1/x.json``) to bytes plus
metadata. Keys here are always ``/``-separated, never start with ``/``, never contain ``..``, and
never contain a character Windows reserves (see ``check_key``).
"""

import os
import re
from pathlib import Path
from typing import Protocol

import boto3

# Valid in an S3 key but not in a Windows path, and no key here needs them. ":" is the dangerous
# one: ``C:/x`` or ``C:x`` makes ``root / key`` leave the root (a drive), and ``name:stream``
# writes a hidden NTFS alternate data stream. Control characters and ``* ? " < > |`` make the
# local write fail or behave differently from S3.
_RESERVED_KEY_CHARS = re.compile(r'[\x00-\x1f:*?"<>|]')


def check_key(key: str) -> str:
    """Reject keys that would behave differently on disk and in S3 (or escape the folder)."""
    parts = key.split("/")
    if (
        not key
        or key.startswith("/")
        or "\\" in key
        or any(p in ("", ".", "..") for p in parts)
        or _RESERVED_KEY_CHARS.search(key)
    ):
        raise ValueError(f"Invalid storage key: {key!r}")
    return key


class Storage(Protocol):
    def put(
        self, key: str, data: bytes, *, content_type: str, cache_control: str | None = None
    ) -> None:
        """Create or replace the object at ``key``."""

    def get(self, key: str) -> bytes | None:
        """The object's bytes, or None if there is no object at ``key``."""

    def list(self, prefix: str = "") -> list[str]:
        """Keys starting with ``prefix``, sorted."""

    def delete(self, key: str) -> None:
        """Remove the object; no error if it doesn't exist."""


class LocalStorage:
    """A folder standing in for a bucket. Writes are atomic (temp file, then rename), like an
    S3 PUT: a reader never sees half an object. Content type and cache control have no meaning
    on disk; the last values per key are kept in ``metadata`` so tests can check them."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.metadata: dict[str, dict] = {}

    def _path(self, key: str) -> Path:
        return self.root / check_key(key)

    def put(
        self, key: str, data: bytes, *, content_type: str, cache_control: str | None = None
    ) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        self.metadata[key] = {"content_type": content_type, "cache_control": cache_control}

    def get(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.is_file() else None

    def list(self, prefix: str = "") -> list[str]:
        if not self.root.is_dir():
            return []
        keys = (p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        return sorted(k for k in keys if k.startswith(prefix) and not k.endswith(".tmp"))

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
        self.metadata.pop(key, None)


class S3Storage:
    """One S3 bucket, or any S3-compatible store such as R2 (pass ``client=r2_client(...)``).
    Credentials come from the environment (SSO profile locally, the OIDC role in CI), never from
    code."""

    def __init__(self, bucket: str, client=None):
        self.bucket = bucket
        self.client = client or boto3.client("s3")

    def put(
        self, key: str, data: bytes, *, content_type: str, cache_control: str | None = None
    ) -> None:
        extra = {"CacheControl": cache_control} if cache_control else {}
        self.client.put_object(
            Bucket=self.bucket, Key=check_key(key), Body=data, ContentType=content_type, **extra
        )

    def get(self, key: str) -> bytes | None:
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=check_key(key))
        except self.client.exceptions.NoSuchKey:
            return None
        return response["Body"].read()

    def list(self, prefix: str = "") -> list[str]:
        paginator = self.client.get_paginator("list_objects_v2")  # 1,000 keys per page
        pages = paginator.paginate(Bucket=self.bucket, Prefix=prefix)
        return sorted(obj["Key"] for page in pages for obj in page.get("Contents", []))

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=check_key(key))  # idempotent in S3


class Cdn(Protocol):
    def invalidate(self, paths: list[str]) -> None:
        """Tell the CDN to drop its cached copies of ``paths`` (URL paths, starting with /)."""


class NoCdn:
    """No invalidation: local development, and Cloudflare (the edge keeps ``latest.json`` for
    its 60 s ``Cache-Control`` only, so a new version shows within about a minute). Records what
    would have been invalidated."""

    def __init__(self):
        self.invalidated: list[str] = []

    def invalidate(self, paths: list[str]) -> None:
        self.invalidated.extend(paths)


def r2_client(endpoint: str, profile: str | None = None):
    """An S3 client for Cloudflare R2, which speaks the S3 API: pass it to ``S3Storage``.

    ``endpoint`` is ``https://<cloudflare account id>.r2.cloudflarestorage.com``. Credentials come
    from an AWS-style profile (``~/.aws/credentials``) holding the R2 token's access key, kept
    apart from the AWS SSO profile; ``None`` uses the environment's default credentials.
    """
    from botocore.config import Config

    session = boto3.Session(profile_name=profile)
    return session.client(
        "s3",
        endpoint_url=endpoint,
        region_name="auto",  # R2 has no AWS regions; "auto" is its documented value
        # Newer boto3 adds integrity checksums to every request by default; R2 doesn't accept
        # all of them, so only send them where the API requires it (Cloudflare's advice).
        config=Config(
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
