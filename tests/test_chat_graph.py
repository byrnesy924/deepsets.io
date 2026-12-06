import hashlib
import json

import pytest

from src.chat.graph import GraphLoader
from src.graph_contract import ContractError
from tests.chat_helpers import SAMPLE

BASE = "https://example.test/graph/v1/"
GRAPH_BYTES = SAMPLE.read_bytes()
VERSION = json.loads(GRAPH_BYTES)["graphVersion"]


class FakeSite:
    """latest.json + version files, with a request counter and a switch to break it."""

    def __init__(self):
        self.files = {}
        self.requests = []
        self.down = False
        self.publish(VERSION, GRAPH_BYTES)

    def publish(self, version, data, sha=None):
        self.files[f"{BASE}{version}.json"] = data
        pointer = {"graphVersion": version, "url": f"{version}.json",
                   "sha256": sha or hashlib.sha256(data).hexdigest()}  # fmt: skip
        self.files[f"{BASE}latest.json"] = json.dumps(pointer).encode()

    def fetch(self, url):
        self.requests.append(url)
        if self.down:
            raise OSError("site down")
        return self.files[url]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def site():
    return FakeSite()


@pytest.fixture
def clock():
    return Clock()


def loader(site, clock):
    return GraphLoader(BASE, fetch=site.fetch, clock=clock)


def test_loads_the_graph_the_pointer_names(site, clock):
    graph = loader(site, clock).get()
    assert graph.graph_version == VERSION
    assert graph.has_node("Ben UFO") and graph.has_island(1)
    assert "Joy Orbison" in graph.neighbours["Ben UFO"]
    assert site.requests == [f"{BASE}latest.json", f"{BASE}{VERSION}.json"]


def test_pointer_is_re_read_at_most_once_a_minute(site, clock):
    graphs = loader(site, clock)
    graphs.get()
    clock.now += 30
    graphs.get()
    assert len(site.requests) == 2  # nothing new within 60 s
    clock.now += 31
    graphs.get()
    assert site.requests[-1] == f"{BASE}latest.json"  # pointer re-read...
    assert len(site.requests) == 3  # ...but the unchanged version file is not re-downloaded


def test_keeps_serving_the_old_graph_when_a_refresh_fails(site, clock):
    graphs = loader(site, clock)
    first = graphs.get()
    site.down = True
    clock.now += 61
    assert graphs.get() is first


def test_first_load_failure_is_an_error(site, clock):
    site.down = True
    with pytest.raises(OSError):
        loader(site, clock).get()


def test_rejects_a_file_that_doesnt_match_the_pointer_hash(site, clock):
    site.publish(VERSION, GRAPH_BYTES, sha="0" * 64)
    with pytest.raises(ContractError):
        loader(site, clock).get()


def test_rejects_a_pointer_naming_another_version(site, clock):
    other = "20990101T000000Z-00000000"
    site.publish(other, GRAPH_BYTES)  # the file inside still says VERSION
    with pytest.raises(ContractError):
        loader(site, clock).get()
