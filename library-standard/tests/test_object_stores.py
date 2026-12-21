#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The memory and filesystem object stores keep the same blob and reference semantics."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore
from mas.library.standard.lib.object_store.memory import MemoryObjectStore
from mas.runtime.contracts.object_store import (
    KeyRefused,
    ObjectMissing,
    RefRefused,
    StoreFull,
    StoreUnavailable,
    digest_of,
)


@pytest.fixture(params=["memory", "filesystem"])
def make(request, tmp_path: Path):
    def build(max_bytes: int | None = None):
        if request.param == "memory":
            return MemoryObjectStore(max_bytes=max_bytes)
        return FilesystemObjectStore(tmp_path / "objs", max_bytes=max_bytes)

    return build


def test_put_get_has_list_delete(make):
    store = make()
    key = store.put(b"hello")
    assert key == digest_of(b"hello")
    assert store.put(b"hello") == key  # same bytes, same key, stored once
    assert store.put(b"hello", key=key) == key
    assert store.get(key) == b"hello"
    assert store.has(key)
    assert not store.has("not a key")
    other = store.put(b"abc")
    assert [(i.key, i.size) for i in store.list()] == sorted([(key, 5), (other, 3)])
    assert store.delete(key) is True
    assert store.delete(key) is False
    assert not store.has(key)
    with pytest.raises(ObjectMissing):
        store.get(key)


def test_malformed_keys_and_bad_payloads_are_refused(make):
    store = make()
    with pytest.raises(KeyRefused):
        store.get("zz")
    with pytest.raises(KeyRefused):
        store.delete("zz")
    with pytest.raises(KeyRefused):
        store.put(b"x", key=digest_of(b"y"))
    with pytest.raises(TypeError):
        store.put("text")  # type: ignore[arg-type]


def test_max_bytes_caps_the_blobs(make):
    store = make(max_bytes=6)
    store.put(b"abcd")
    store.put(b"abcd")  # already held: no growth
    with pytest.raises(StoreFull):
        store.put(b"efg")
    key = store.put(b"ef")
    assert store.has(key)
    store.delete(key)
    store.put(b"gh")


def test_references_point_at_held_blobs(make):
    store = make()
    key = store.put(b"one")
    assert store.get_ref("head") is None
    with pytest.raises(ObjectMissing):
        store.set_ref("head", digest_of(b"unheld"))
    store.set_ref("head", key)
    store.set_ref("a/b", key)
    assert store.get_ref("head") == key
    assert store.list_refs() == {"a/b": key, "head": key}
    assert store.delete_ref("head") is True
    assert store.delete_ref("head") is False
    assert store.list_refs() == {"a/b": key}
    with pytest.raises(RefRefused):
        store.get_ref("")
    with pytest.raises(RefRefused):
        store.delete_ref("")


def test_from_spec_reads_parameters(tmp_path: Path):
    mem = MemoryObjectStore.from_spec({"max_bytes": 3})
    assert mem.max_bytes == 3
    assert MemoryObjectStore.from_spec().max_bytes is None
    fs = FilesystemObjectStore.from_spec({"path": str(tmp_path / "o"), "max_bytes": 9})
    assert fs.max_bytes == 9
    assert fs.directory == tmp_path / "o"
    assert fs.used() == 0
    fs.put(b"four")
    assert fs.used() == 4


def test_filesystem_store_reports_an_unreachable_directory(tmp_path: Path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    store = FilesystemObjectStore(blocker / "objs")
    with pytest.raises(StoreUnavailable):
        store.put(b"x")
    with pytest.raises(StoreUnavailable):
        store.get(digest_of(b"x"))
    with pytest.raises(StoreUnavailable):
        store.get_ref("r")
    assert store.list() == []
    assert not store.has(digest_of(b"x"))


def test_filesystem_store_reports_unreadable_entries(tmp_path: Path):
    store = FilesystemObjectStore(tmp_path / "objs")
    key = digest_of(b"x")
    (tmp_path / "objs" / f"{key}.blob").mkdir(parents=True)  # a directory where a blob should be
    with pytest.raises(StoreUnavailable):
        store.get(key)
    with pytest.raises(StoreUnavailable):
        store.delete(key)
    with pytest.raises(StoreUnavailable):
        store.put(b"x")  # the rename over a directory fails, the temp file is cleaned up
    assert [p.name for p in (tmp_path / "objs").iterdir() if p.name.endswith(".tmp")] == []
    refs = tmp_path / "objs" / "refs"
    (refs / "bad.ref").mkdir(parents=True)
    with pytest.raises(StoreUnavailable):
        store.get_ref("bad")
    with pytest.raises(StoreUnavailable):
        store.delete_ref("bad")
    with pytest.raises(StoreUnavailable):
        store.list_refs()
    good = store.put(b"y")
    with pytest.raises(StoreUnavailable):
        store.set_ref("bad", good)


def test_filesystem_store_ignores_stray_files(tmp_path: Path):
    store = FilesystemObjectStore(tmp_path)
    (tmp_path / "stray.blob").write_text("x", encoding="utf-8")
    assert store.list() == []
    assert store.list_refs() == {}
