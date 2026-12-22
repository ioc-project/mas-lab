#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The object_store kit is mutation-tested: each broken store turns its named invariant red; real ones pass."""

from __future__ import annotations

import hashlib

import pytest
from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore
from mas.library.standard.lib.object_store.memory import MemoryObjectStore
from mas.runtime.contracts.object_store import KeyRefused, ObjectInfo, ObjectMissing, StoreFull
from mas.testkit.contracts.object_store import (
    INVARIANTS,
    DictObjectStore,
    ObjectStoreConformance,
    ObjectStoreSubject,
    run_invariants,
)


class TestDictStore(ObjectStoreConformance):
    plugin_class = DictObjectStore


class TestMemoryStore(ObjectStoreConformance):
    plugin_class = MemoryObjectStore


class TestFilesystemStore(ObjectStoreConformance):
    plugin_class = FilesystemObjectStore


def _red(cls: type) -> set[str]:
    report = run_invariants(ObjectStoreSubject(lambda: cls, cls.__name__))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class BadSchema(DictObjectStore):
    CAPABILITIES = {"blobs": True, "refs": False}


class AcceptsAnyParam(DictObjectStore):
    PARAMS_SCHEMA = {"type": "object", "examples": [{}]}


class NotADigest(DictObjectStore):
    def put(self, data, key=None):
        digest = hashlib.md5(bytes(data)).hexdigest() * 2
        self.blobs[digest] = bytes(data)
        return digest


class StoresTwice(DictObjectStore):
    def put(self, data, key=None):
        digest = hashlib.sha256(bytes(data)).hexdigest()
        self.blobs[digest] = bytes(data)
        self._n = getattr(self, "_n", 0) + 1
        self.blobs[f"{digest[:-2]}{self._n:02d}"] = bytes(data)
        return digest


class TrustsTheKey(DictObjectStore):
    def put(self, data, key=None):
        digest = key or hashlib.sha256(bytes(data)).hexdigest()
        self.blobs[digest] = bytes(data)
        return digest


class UsesKeyAsPath(DictObjectStore):
    @staticmethod
    def _check(key):
        return None

    def get(self, key):
        if key in ("", "../x") or not isinstance(key, str):
            return b""
        return super().get(key)


class DeleteRaises(DictObjectStore):
    def delete(self, key):
        self._check(key)
        if key not in self.blobs:
            raise ObjectMissing(key)
        return bool(self.blobs.pop(key))


class Unsorted(DictObjectStore):
    def list(self):
        return [ObjectInfo(k, len(v)) for k, v in sorted(self.blobs.items(), reverse=True)]


class Unbounded(DictObjectStore):
    def put(self, data, key=None):
        self.max_bytes = None
        return super().put(data, key)


class FakesRefs(DictObjectStore):
    CAPABILITIES = {"blobs": True, "refs": False, "cas": False, "fencing": False}

    def set_ref(self, name, key):
        return True


class FirstWriterWins(DictObjectStore):
    def set_ref(self, name, key):
        if name not in self.refs:
            super().set_ref(name, key)


class PointsAtGhosts(DictObjectStore):
    def set_ref(self, name, key):
        self.refs[name] = key


class BlobOwnsItsRefs(DictObjectStore):
    def delete(self, key):
        self.refs = {n: k for n, k in self.refs.items() if k != key}
        return super().delete(key)


class NameIsAPath(DictObjectStore):
    def set_ref(self, name, key):
        self._check(key)
        self.refs[name] = key

    def get_ref(self, name):
        return self.refs.get(name)

    def delete_ref(self, name):
        return self.refs.pop(name, None) is not None


class KeepsTheBuffer(DictObjectStore):
    def put(self, data, key=None):
        digest = super().put(data, key)
        self.blobs[digest] = data
        return digest


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (BadSchema, "OS-01"),
        (AcceptsAnyParam, "OS-02"),
        (NotADigest, "OS-03"),
        (StoresTwice, "OS-04"),
        (TrustsTheKey, "OS-05"),
        (UsesKeyAsPath, "OS-06"),
        (DeleteRaises, "OS-07"),
        (Unsorted, "OS-08"),
        (Unbounded, "OS-09"),
        (FakesRefs, "OS-10"),
        (KeepsTheBuffer, "OS-11"),
        (FirstWriterWins, "OS-12"),
        (PointsAtGhosts, "OS-12"),
        (BlobOwnsItsRefs, "OS-12"),
        (NameIsAPath, "OS-13"),
    ],
)
def test_a_broken_store_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert inv_id in _red(mutant)


def test_every_invariant_has_a_mutant() -> None:
    assert set(INVARIANTS) == {f"OS-{i:02d}" for i in range(1, 14)}


def test_the_filesystem_store_keeps_blobs_across_instances(tmp_path) -> None:
    key = FilesystemObjectStore(tmp_path).put(b"kept")
    assert FilesystemObjectStore(tmp_path).get(key) == b"kept"
    with pytest.raises(StoreFull):
        FilesystemObjectStore(tmp_path, max_bytes=5).put(b"more than five")
    with pytest.raises(KeyRefused):
        FilesystemObjectStore(tmp_path).get("../etc/passwd")


def test_the_filesystem_store_keeps_references_across_instances(tmp_path) -> None:
    store = FilesystemObjectStore(tmp_path)
    key = store.put(b"kept")
    store.set_ref("routing/latest", key)
    assert FilesystemObjectStore(tmp_path).get_ref("routing/latest") == key
    assert FilesystemObjectStore(tmp_path).list_refs() == {"routing/latest": key}
    assert [i.key for i in FilesystemObjectStore(tmp_path).list()] == [key]  # a reference is not a blob
