import gzip
import hashlib
import json

import pytest

from src.chat.sets import LATEST_KEY, PREFIX, SetLists, SetListsLoader
from src.storage import LocalStorage


def _set(set_id, title="Set", djs=("Skream",), day="2020-01-01", tracks=()):
    return {
        "set_id": set_id, "site": "1001tracklists", "platforms": ["BoilerRoom"],
        "set_url": f"https://example.test/{set_id}", "title": title, "dj_names": list(djs),
        "set_date": day, "event": None, "genres": [], "duration": None,
        "track_count": len(tracks), "ided_count": None, "tracks": list(tracks),
        "links": [{"link_type": "youtube", "media_id": "v", "url": None}],
    }  # fmt: skip


def _track(position, title):
    return {
        "position": position, "text": f"A - {title}", "title": title, "artist": "A",
        "label": None, "artist_names": ["A"], "artist_roles": ["artist"], "remix_type": None,
        "is_played_with": False, "cue_seconds": None, "id_status": "full_id", "track_url": None,
    }  # fmt: skip


def publish(storage, version, sets, sha=None):
    data = gzip.compress(json.dumps({"schemaVersion": 1, "sets": sets}).encode())
    key = f"{PREFIX}{version}.json.gz"
    storage.put(key, data, content_type="x")
    pointer = {"version": version, "key": key, "sha256": sha or hashlib.sha256(data).hexdigest()}
    storage.put(LATEST_KEY, json.dumps(pointer).encode(), content_type="x")


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path)


def test_payload_becomes_sets_tracklists_and_a_dj_index():
    sets = [
        _set("a", djs=("Skream",), day="2015-01-01", tracks=[_track(1, "T")]),
        _set("b", djs=("SKREAM", "Benga"), day=None),
    ]
    data = SetLists.from_payload("v1", {"schemaVersion": 1, "sets": sets})
    assert data.tracklist("a")[0].artist_names == ("A",)
    assert data.tracklist("missing") == ()
    assert data.sets["a"].links[0].media_id == "v"
    assert [s.set_id for s in data.sets_for_dj("skream")] == ["a", "b"]  # undated last


def test_a_different_schema_is_refused():
    with pytest.raises(ValueError):
        SetLists.from_payload("v1", {"schemaVersion": 2, "sets": []})


def test_loader_follows_the_pointer_within_its_ttl(storage):
    publish(storage, "v1", [_set("a", title="One")])
    now = [0.0]
    loader = SetListsLoader(storage, ttl=60, clock=lambda: now[0])
    first = loader.get()
    publish(storage, "v2", [_set("a", title="Two")])
    assert loader.get() is first  # within the TTL
    now[0] = 61
    assert loader.get().sets["a"].title == "Two"


def test_loader_refuses_a_bad_hash_and_keeps_serving_old_data(storage):
    publish(storage, "v1", [_set("a")])
    now = [0.0]
    loader = SetListsLoader(storage, ttl=60, clock=lambda: now[0])
    loader.get()
    publish(storage, "v2", [_set("a", title="Tampered")], sha="0" * 64)
    now[0] = 61
    assert loader.get().version == "v1"


def test_loader_raises_when_nothing_is_published(storage):
    with pytest.raises(FileNotFoundError):
        SetListsLoader(storage).get()
