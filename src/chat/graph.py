"""The live graph for the chat, loaded exactly as the browser loads it (contract part 2).

The chat must reason over the graph the visitor sees, so it reads the same public files:
`<base>/latest.json` (the pointer), then the version file it names. No credentials: the graph is
public. While the Lambda stays warm the graph is kept in memory; the pointer is re-read at most
once a minute (its own cache time), and the version file only when the pointer moves.
"""

import hashlib
import json
import logging
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urljoin

from src.graph_contract import ContractError, load_graph

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://map.deepsets.io/graph/v1/"
POINTER_TTL_SECONDS = 60.0  # latest.json's Cache-Control


@dataclass(frozen=True)
class ChatGraph:
    """One graph version, read-only. ``nodes``/``edges`` are the file's own records."""

    graph_version: str
    nodes: Mapping[str, dict]  # id -> node record (label, community, size, degree, x, y)
    edges: tuple[dict, ...]  # source, target, type, weight (directed, as exported)
    neighbours: Mapping[str, frozenset[str]]  # linked in either direction
    islands: Mapping[int, tuple[str, ...]]  # community -> its node ids

    @classmethod
    def from_payload(cls, payload: dict) -> "ChatGraph":
        nodes = {n["id"]: n for n in payload["nodes"]}
        neighbours: dict[str, set[str]] = {node_id: set() for node_id in nodes}
        for edge in payload["edges"]:
            neighbours[edge["source"]].add(edge["target"])
            neighbours[edge["target"]].add(edge["source"])
        islands: dict[int, list[str]] = {}
        for node_id, node in nodes.items():
            if isinstance(node.get("community"), int):
                islands.setdefault(node["community"], []).append(node_id)
        return cls(
            graph_version=payload["graphVersion"],
            nodes=nodes,
            edges=tuple(payload["edges"]),
            neighbours={k: frozenset(v) for k, v in neighbours.items()},
            islands={k: tuple(v) for k, v in islands.items()},
        )

    def has_node(self, node_id: str) -> bool:
        return node_id in self.nodes

    def has_island(self, key: int) -> bool:
        return key in self.islands


def fetch_bytes(url: str, timeout: float = 10.0) -> bytes:
    """GET a URL (https:, or file: for local development)."""
    request = urllib.request.Request(url, headers={"User-Agent": "deepsets-chat/1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


class GraphLoader:
    """Serves the current graph; reloads when `latest.json` names a new version.

    If a refresh fails but a graph is already loaded, the old one keeps serving (logged) and the
    next request tries again: a hiccup on the pointer never takes the chat down.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        fetch: Callable[[str], bytes] = fetch_bytes,
        pointer_ttl: float = POINTER_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self._fetch = fetch
        self._ttl = pointer_ttl
        self._clock = clock
        self._graph: ChatGraph | None = None
        self._checked_at = 0.0

    def get(self) -> ChatGraph:
        """The current graph. Blocking (network); call it from a worker thread."""
        now = self._clock()
        if self._graph is not None and now - self._checked_at < self._ttl:
            return self._graph
        try:
            self._graph = self._refresh()
        except Exception:
            if self._graph is None:
                raise
            log.exception("graph refresh failed; still serving %s", self._graph.graph_version)
        self._checked_at = now
        return self._graph

    def _refresh(self) -> ChatGraph:
        pointer = json.loads(self._fetch(self.base_url + "latest.json"))
        version = pointer["graphVersion"]
        if self._graph is not None and self._graph.graph_version == version:
            return self._graph
        data = self._fetch(urljoin(self.base_url, pointer["url"]))
        if pointer.get("sha256") and hashlib.sha256(data).hexdigest() != pointer["sha256"]:
            raise ContractError([f"{pointer['url']} doesn't match the sha256 in latest.json"])
        payload = load_graph(data)  # the contract's invariant checks
        if payload["graphVersion"] != version:
            raise ContractError(
                [f"latest.json names {version}, the file is {payload['graphVersion']}"]
            )
        log.info("loaded graph %s (%d nodes)", version, len(payload["nodes"]))
        return ChatGraph.from_payload(payload)
