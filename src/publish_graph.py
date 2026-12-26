"""Publish the exported web graph: make a new graph live safely, or roll back.

Design: docs/backend_deisgn.md ("Publishing a new graph"); walkthrough: docs/pipeline_map.md,
stage 5. The order is what makes it safe:

1. check the graph's invariants (``src/graph_contract.py``)     nothing uploaded on failure
2. skip if ``latest.json`` already names identical data          idempotent
3. upload ``graph/v1/<graphVersion>.json`` and read it back       never point at a bad file
   and the edge plays, ``plays/v1/<graphVersion>/<shard>.json``
   and the artist sets, ``graph/v1/<graphVersion>.sets.json``
4. upload the layout state and manifest (private bucket)        the next export can warm-start
5. move the pointer ``graph/v1/latest.json`` and invalidate it   the moment it goes live
6. delete graph files beyond the newest ``KEEP_VERSIONS``         never the current or previous

Run (``--target local`` writes to ``data/processed/publish/{public,private}/``):

    uv run python -m src.publish_graph publish
    uv run python -m src.publish_graph status
    uv run python -m src.publish_graph rollback <graphVersion>
    uv run python -m src.publish_graph pull-state     # before an export, from Phase 3 on

``--target s3`` writes the public files to Cloudflare R2 and the private ones to AWS S3. Settings
come from environment variables (or the matching flags):

    BRA_PUBLIC_BUCKET    R2 bucket, served at map.deepsets.io/graph/ (infra/edge: graph_bucket)
    BRA_R2_ENDPOINT      https://<cloudflare account id>.r2.cloudflarestorage.com (r2_endpoint)
    BRA_R2_PROFILE       ~/.aws/credentials profile holding the R2 token's keys (default "r2")
    BRA_PRIVATE_BUCKET   AWS bucket (infra/pipeline: private_bucket); credentials from AWS_PROFILE

Without ``BRA_R2_ENDPOINT`` the public bucket is a plain AWS S3 bucket.
"""

import hashlib
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from src.graph_contract import GRAPH_VERSION_RE, ContractError, load_graph, sha8
from src.storage import LocalStorage, NoCdn, S3Storage, r2_client
from src.utils.data_loading import PATHS
from src.web_plays import plays_hash
from src.web_sets import sets_hash

GRAPH_PREFIX = "graph/v1/"
POINTER_KEY = f"{GRAPH_PREFIX}latest.json"
POINTER_URL_PATH = f"/{POINTER_KEY}"  # what a CDN would be asked to invalidate
STATE_PREFIX = "web-state/"
PLAYS_PREFIX = "plays/v1/"  # public bucket, but only the Worker's plays API reads it
JSON = "application/json"
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"  # a version's file never changes
CACHE_POINTER = "public, max-age=60"  # a new version is visible within a minute
KEEP_VERSIONS = 10
LOCAL_PUBLISH_DIR = PATHS.processed.dir / "publish"


class PublishError(RuntimeError):
    """Publishing stopped; the pointer was not moved."""


def graph_key(graph_version: str) -> str:
    return f"{GRAPH_PREFIX}{graph_version}.json"


def sets_key(graph_version: str) -> str:
    """Served by the Worker's ``/graph/*`` route like the graph (contract part 5, "Artist sets")."""
    return f"{GRAPH_PREFIX}{graph_version}.sets.json"


def plays_key(graph_version: str, shard: str) -> str:
    return f"{PLAYS_PREFIX}{graph_version}/{shard}.json"


def state_key(graph_version: str, name: str) -> str:
    return f"{STATE_PREFIX}{graph_version}/{name}"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Pointer:
    """``latest.json``: which graph is live. ``url`` is relative to the pointer's own URL, so it
    works on any host and under any prefix (Cloudflare, the dev server, a folder)."""

    graph_version: str
    sha256: str

    @property
    def url(self) -> str:
        return f"{self.graph_version}.json"

    def to_bytes(self) -> bytes:
        body = {"graphVersion": self.graph_version, "url": self.url, "sha256": self.sha256}
        return json.dumps(body, indent=2).encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes) -> "Pointer":
        body = json.loads(data)
        return cls(graph_version=body["graphVersion"], sha256=body["sha256"])


@dataclass
class Result:
    status: str  # "published" | "unchanged" | "rolled back"
    graph_version: str
    previous: str | None = None
    deleted: list[str] = field(default_factory=list)


def read_pointer(public) -> Pointer | None:
    data = public.get(POINTER_KEY)
    return Pointer.from_bytes(data) if data is not None else None


def write_pointer(public, cdn, pointer: Pointer) -> None:
    public.put(POINTER_KEY, pointer.to_bytes(), content_type=JSON, cache_control=CACHE_POINTER)
    cdn.invalidate([POINTER_URL_PATH])


def published_versions(public) -> list[str]:
    """Graph versions with a file in the public bucket, oldest first (the ids sort by time)."""
    stems = (k.removeprefix(GRAPH_PREFIX).removesuffix(".json") for k in public.list(GRAPH_PREFIX))
    return sorted(s for s in stems if GRAPH_VERSION_RE.match(s))


def apply_retention(public, keep: int, protect: set[str]) -> list[str]:
    """Delete graph files beyond the newest ``keep``, except ``protect``ed versions. S3
    lifecycle rules can't express "keep the newest N keys", so this does it. Layout states and
    manifests are small and kept forever."""
    versions = published_versions(public)
    doomed = [v for v in versions[: max(len(versions) - keep, 0)] if v not in protect]
    for version in doomed:
        public.delete(graph_key(version))
        public.delete(sets_key(version))
        for key in public.list(f"{PLAYS_PREFIX}{version}/"):
            public.delete(key)
    return doomed


def publish(
    graph: bytes,
    layout_state: bytes,
    manifest: dict,
    *,
    public,
    private,
    cdn,
    plays: Mapping[str, bytes],
    sets: bytes | None = None,
    keep: int = KEEP_VERSIONS,
) -> Result:
    """Make ``graph`` live, following the six steps in the module docstring."""
    # 1. Check. Nothing is uploaded unless all the files are sound and belong together.
    payload = load_graph(graph)  # raises ContractError
    version = payload["graphVersion"]
    if manifest.get("graphVersion") != version:
        raise PublishError(
            f"manifest is for {manifest.get('graphVersion')}, graph is {version}: "
            "the files come from different exports"
        )
    if payload.get("playsHash") != plays_hash(plays):
        raise PublishError("the plays files don't match the graph's playsHash: export again")
    if payload.get("setsHash") != (sets_hash(sets) if sets is not None else None):
        raise PublishError("the sets file doesn't match the graph's setsHash: export again")
    try:
        json.loads(layout_state)
    except json.JSONDecodeError as err:
        raise PublishError(f"layout state is not valid JSON: {err}") from err

    # 2. Skip identical data (the time part of the id differs; the content part doesn't).
    current = read_pointer(public)
    if current is not None and sha8(current.graph_version) == sha8(version):
        return Result("unchanged", current.graph_version)

    # 3. Upload the graph, then read it back: the pointer must never name a bad file.
    digest = sha256(graph)
    key = graph_key(version)
    public.put(key, graph, content_type=JSON, cache_control=CACHE_IMMUTABLE)
    stored = public.get(key)
    if stored is None or sha256(stored) != digest:
        raise PublishError(f"read-back of {key} doesn't match what was uploaded")

    for shard, data in plays.items():
        public.put(
            plays_key(version, shard), data, content_type=JSON, cache_control=CACHE_IMMUTABLE
        )
    if sets is not None:
        public.put(sets_key(version), sets, content_type=JSON, cache_control=CACHE_IMMUTABLE)

    # 4. The state the next export warm-starts from, and the lineage, in the private bucket.
    private.put(state_key(version, "layout_state.json"), layout_state, content_type=JSON)
    full_manifest = {
        **manifest,
        "sha256": digest,
        "publishedAt": datetime.now(UTC).isoformat(timespec="seconds"),
        "previousGraphVersion": current.graph_version if current else None,
    }
    private.put(
        state_key(version, "manifest.json"),
        json.dumps(full_manifest, indent=2).encode("utf-8"),
        content_type=JSON,
    )

    # 5. Go live.
    write_pointer(public, cdn, Pointer(version, digest))

    # 6. Tidy up, keeping the live version and the one before it (open tabs may still use it).
    protect = {version} | ({current.graph_version} if current else set())
    deleted = apply_retention(public, keep, protect)
    return Result("published", version, current.graph_version if current else None, deleted)


def rollback(version: str, *, public, private, cdn) -> Result:
    """Point ``latest.json`` back at an earlier version whose file still exists. The next
    export warm-starts from that version's layout state."""
    data = public.get(graph_key(version))
    if data is None:
        raise PublishError(f"{version} is not in the public bucket (deleted by retention?)")
    load_graph(data)  # still a valid graph
    if private.get(state_key(version, "layout_state.json")) is None:
        raise PublishError(f"no layout state for {version}: the next export couldn't warm-start")
    current = read_pointer(public)
    write_pointer(public, cdn, Pointer(version, sha256(data)))
    return Result("rolled back", version, current.graph_version if current else None)


def pull_state(*, public, private, dest: Path) -> str | None:
    """Download the layout state of the live graph to ``dest``, so the next export warm-starts
    from what is actually published. A different local file is kept as ``<name>.bak``.
    Returns the live graph version, or None if nothing is published yet (``dest`` untouched)."""
    current = read_pointer(public)
    if current is None:
        return None
    state = private.get(state_key(current.graph_version, "layout_state.json"))
    if state is None:
        raise PublishError(f"no layout state stored for the live graph {current.graph_version}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.read_bytes() != state:
        dest.replace(dest.with_name(dest.name + ".bak"))
    dest.write_bytes(state)
    return current.graph_version


def status(*, public, private) -> dict:
    current = read_pointer(public)
    return {
        "live": current.graph_version if current else None,
        "versions": [
            {
                "graphVersion": v,
                "live": current is not None and v == current.graph_version,
                "hasState": private.get(state_key(v, "layout_state.json")) is not None,
            }
            for v in published_versions(public)
        ],
    }


def make_targets(args) -> tuple:
    """(public, private, cdn) for the chosen target."""
    if args.target == "local":
        return (
            LocalStorage(LOCAL_PUBLISH_DIR / "public"),
            LocalStorage(LOCAL_PUBLISH_DIR / "private"),
            NoCdn(),
        )
    if not args.public_bucket or not args.private_bucket:
        sys.exit("--target s3 needs BRA_PUBLIC_BUCKET and BRA_PRIVATE_BUCKET (or the flags)")
    public_client = r2_client(args.r2_endpoint, args.r2_profile) if args.r2_endpoint else None
    return (
        S3Storage(args.public_bucket, client=public_client),
        S3Storage(args.private_bucket),
        NoCdn(),  # Cloudflare: latest.json's 60 s Cache-Control is the only staleness
    )


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", choices=["local", "s3"], default="local")
    parser.add_argument("--public-bucket", default=os.environ.get("BRA_PUBLIC_BUCKET"))
    parser.add_argument("--private-bucket", default=os.environ.get("BRA_PRIVATE_BUCKET"))
    parser.add_argument("--r2-endpoint", default=os.environ.get("BRA_R2_ENDPOINT"))
    parser.add_argument("--r2-profile", default=os.environ.get("BRA_R2_PROFILE", "r2"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("publish", help="publish data/processed/web/graph.v1.json")
    commands.add_parser("status", help="what is live and what is kept")
    commands.add_parser("pull-state", help="download the live graph's layout state")
    commands.add_parser("rollback", help="point latest.json at an earlier version").add_argument(
        "graph_version"
    )
    args = parser.parse_args(argv)
    public, private, cdn = make_targets(args)

    try:
        if args.command == "publish":
            result = publish(
                PATHS.processed.web_graph.read_bytes(),
                PATHS.processed.web_layout_state.read_bytes(),
                json.loads(PATHS.processed.web_graph_manifest.read_text(encoding="utf-8")),
                public=public,
                private=private,
                cdn=cdn,
                plays={p.stem: p.read_bytes() for p in PATHS.processed.web_plays.glob("*.json")},
                sets=(
                    PATHS.processed.web_sets.read_bytes()
                    if PATHS.processed.web_sets.is_file()
                    else None
                ),
            )
            print(f"{result.status}: {result.graph_version} (previous: {result.previous})")
            for version in result.deleted:
                print(f"  retention: deleted {graph_key(version)}")
        elif args.command == "rollback":
            result = rollback(args.graph_version, public=public, private=private, cdn=cdn)
            print(f"rolled back to {result.graph_version} (was {result.previous})")
        elif args.command == "pull-state":
            dest = PATHS.processed.web_layout_state
            version = pull_state(public=public, private=private, dest=dest)
            print(f"layout state of {version} -> {dest}" if version else "nothing published yet")
        else:
            print(json.dumps(status(public=public, private=private), indent=2))
    except (ContractError, PublishError, FileNotFoundError) as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
