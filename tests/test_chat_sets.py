import gzip
import hashlib
import json

import pytest

from src.chat.sets import (
    LATEST_KEY,
    PREFIX,
    SCHEMA_VERSION,
    TABLES_LATEST_KEY,
    SetLists,
    SetListsLoader,
)
from src.storage import LocalStorage


def _set(set_id, djs=("Skream",), day="2020-01-01", tracks=()):
    return {
        "set_id": set_id, "dj_names": list(djs), "set_date": day, "genres": [],
        "track_count": len(tracks), "site": None, "platforms": [], "set_url": None,
        "tracks": list(tracks),
    }  # fmt: skip


def _track(position, title):
    return {
        "position": position, "title": title, "artist": "A", "artist_names": ["A"],
        "remixers": [], "genre": None, "text": None, "label": None, "track_url": None,
        "id_status": None, "is_played_with": False, "cue_seconds": None,
    }  # fmt: skip


def _payload(sets, schema=SCHEMA_VERSION):
    return {"schemaVersion": schema, "silverRunId": "run1", "sets": sets}


def publish(storage, version, sets, sha=None):
    data = gzip.compress(json.dumps(_payload(sets)).encode())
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
    data = SetLists.from_payload("v1", _payload(sets))
    assert data.silver_run_id == "run1"
    assert data.tracklist("a")[0].artist_names == ("A",)
    assert data.tracklist("missing") == ()
    assert [s.set_id for s in data.sets_for_dj("skream")] == ["a", "b"]  # undated last


def test_another_schema_is_refused():
    with pytest.raises(ValueError):
        SetLists.from_payload("v1", _payload([], schema=1))


def test_loader_follows_the_pointer_within_its_ttl(storage):
    publish(storage, "v1", [_set("a", djs=("One",))])
    now = [0.0]
    loader = SetListsLoader(storage, ttl=60, clock=lambda: now[0])
    first = loader.get()
    publish(storage, "v2", [_set("a", djs=("Two",))])
    assert loader.get() is first  # within the TTL
    now[0] = 61
    assert loader.get().sets["a"].dj_names == ("Two",)


def test_loader_refuses_a_bad_hash_and_keeps_serving_old_data(storage):
    publish(storage, "v1", [_set("a")])
    now = [0.0]
    loader = SetListsLoader(storage, ttl=60, clock=lambda: now[0])
    loader.get()
    publish(storage, "v2", [_set("a")], sha="0" * 64)
    now[0] = 61
    assert loader.get().version == "v1"


def test_loader_raises_when_nothing_is_published(storage):
    with pytest.raises(FileNotFoundError):
        SetListsLoader(storage).get()


class _NoTablesAccess(LocalStorage):
    """As on Lambda without ListBucket: a missing tables pointer is AccessDenied, not None."""

    def get(self, key):
        if key == TABLES_LATEST_KEY:
            raise PermissionError("AccessDenied")
        return super().get(key)


def test_loader_falls_back_to_the_older_file_without_tables(tmp_path):
    storage = _NoTablesAccess(tmp_path)
    publish(storage, "v1", [_set("a")])
    data = SetListsLoader(storage).get()
    assert data.version == "v1" and data.artists == {}
