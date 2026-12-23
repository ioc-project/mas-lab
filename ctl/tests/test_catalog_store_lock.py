#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import threading
from pathlib import Path

import pytest
from mas.ctl.library.lock import ArtifactLock, LockEntry, read_lock, write_lock
from mas.ctl.library.store import ArtifactStore
from mas.runtime.catalog.digest import bundle_digest
from mas.runtime.catalog.errors import DigestMismatch


def _tree(root: Path, name: str = "hello") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: hello\ndescription: hi\n---\nbody\n", encoding="utf-8")
    return folder


def test_put_is_atomic_and_get_verifies(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "cache", max_bytes=10_000_000)
    tree = _tree(tmp_path / "src")
    digest = bundle_digest(tree)
    dest = store.put("lib", "skill", "hello", digest, tree)
    assert (dest / ".complete").is_file()
    assert store.get("lib", "skill", "hello", digest) == dest


def test_corrupt_cache_is_deleted(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "cache", max_bytes=10_000_000)
    tree = _tree(tmp_path / "src")
    digest = bundle_digest(tree)
    dest = store.put("lib", "skill", "hello", digest, tree)
    (dest / "SKILL.md").write_text("tampered", encoding="utf-8")
    with pytest.raises(DigestMismatch):
        store.get("lib", "skill", "hello", digest)
    assert not dest.exists()


def test_lock_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "mas.lock.yaml"
    lock = ArtifactLock(artifacts=[])
    digest = "sha256:" + "ab" * 32
    lock.upsert(LockEntry("team", "skill", "pdf", "latest", "1.2.0", digest, "2026-01-01T00:00:00Z"))
    write_lock(path, lock)
    loaded = read_lock(path)
    found = loaded.find("team", "skill", "pdf", "latest")
    assert found is not None and found.digest == digest


def test_evict_drops_oldest_unpinned(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "cache", max_bytes=80)
    first = _tree(tmp_path / "src-a", "aaaa")
    second = _tree(tmp_path / "src-b", "bbbb")
    d1 = bundle_digest(first)
    d2 = bundle_digest(second)
    a = store.put("lib", "skill", "aaaa", d1, first)
    b = store.put("lib", "skill", "bbbb", d2, second)
    assert b.is_dir()
    assert not a.is_dir()


def test_two_threads_put_the_same_digest(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "cache", max_bytes=10_000_000)
    tree = _tree(tmp_path / "src")
    digest = bundle_digest(tree)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            store.put("lib", "skill", "hello", digest, tree)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    dest = store.get("lib", "skill", "hello", digest)
    assert dest is not None
    assert (dest / "SKILL.md").is_file()


def test_second_put_keeps_a_complete_tree(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "cache", max_bytes=10_000_000)
    tree = _tree(tmp_path / "src")
    digest = bundle_digest(tree)
    dest = store.put("lib", "skill", "hello", digest, tree)
    marker = dest / "SKILL.md"
    inode = marker.stat().st_ino
    again = store.put("lib", "skill", "hello", digest, tree)
    assert again == dest
    assert marker.stat().st_ino == inode


def test_complete_dest_survives_when_the_first_check_misses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = ArtifactStore(tmp_path / "cache", max_bytes=10_000_000)
    tree = _tree(tmp_path / "src")
    digest = bundle_digest(tree)
    dest = store.put("lib", "skill", "hello", digest, tree)
    inode = (dest / "SKILL.md").stat().st_ino
    original = Path.is_file
    seen = {"n": 0}

    def skip_first(self: Path) -> bool:
        if self.name == ".complete" and self.parent.resolve() == dest.resolve():
            seen["n"] += 1
            if seen["n"] == 1:
                return False
        return original(self)

    monkeypatch.setattr(Path, "is_file", skip_first)
    store.put("lib", "skill", "hello", digest, tree)
    assert (dest / "SKILL.md").stat().st_ino == inode


def test_evict_skips_pinned(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "cache", max_bytes=1)
    tree = _tree(tmp_path / "src")
    digest = bundle_digest(tree)
    store.pin(digest)
    dest = store.put("lib", "skill", "hello", digest, tree)
    store.evict()
    assert dest.is_dir()
