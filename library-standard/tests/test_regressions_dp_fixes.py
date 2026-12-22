#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A concurrent sandbox, a memory rewrite, and a related state restore."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
from mas.library.standard.plugins.related_state.copy_dir import CopyDirRelatedState
from mas.library.standard.plugins.sandbox.workdir import WorkdirSandbox
from mas.runtime import hostenv
from mas.runtime.contracts.related_state import RelatedStateRef


def test_workdir_sandbox_concurrent_calls_each_see_their_root(tmp_path: Path) -> None:
    a, b = WorkdirSandbox(tmp_path / "a"), WorkdirSandbox(tmp_path / "b")
    before = os.getcwd()

    async def body() -> str:
        await asyncio.sleep(0.02)
        return os.getcwd()

    async def go() -> list[str]:
        return await asyncio.gather(a.arun(body), b.arun(body), a.arun(body))

    seen = asyncio.run(go())
    assert [Path(p).resolve() for p in seen] == [(tmp_path / n).resolve() for n in "aba"]
    assert os.getcwd() == before


def test_semantic_memory_version_moves_on_a_rewrite() -> None:
    plugin = SemanticMemoryPlugin()
    first = plugin.write_memory("semantic", {"key": "k", "content": "one"})["version"]
    second = plugin.write_memory("semantic", {"key": "k", "content": "two"})["version"]
    other = plugin.write_memory("semantic", {"key": "j", "content": "other"})["version"]
    assert (first, second, other) == (1, 2, 1)


def test_semantic_memory_version_survives_a_snapshot_and_a_store_made_before_versions(tmp_path: Path) -> None:
    # kills: a restore that put every document back at version 1, and an old store with no version column failing
    import sqlite3

    plugin = SemanticMemoryPlugin()
    plugin.write_memory("semantic", {"key": "k", "content": "one"})
    assert plugin.write_memory("semantic", {"key": "k", "content": "two"})["version"] == 2
    plugin.state.before_snapshot()
    saved = plugin.state.documents
    assert [d.version for d in saved] == [2]
    fresh = SemanticMemoryPlugin()
    fresh.state.stored, fresh.state.documents, fresh.state.chunks = True, saved, plugin.state.chunks
    fresh.state.after_restore()
    assert fresh.write_memory("semantic", {"key": "k", "content": "three"})["version"] == 3
    # a checkpoint written before documents had a version loads as version 1
    from mas.library.standard.plugins.memory.memory_semantic import SemanticDocument

    assert SemanticDocument("a", "s", "c", "{}", 1.0, 2.0).version == 1

    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE documents (id TEXT PRIMARY KEY, source TEXT NOT NULL, content TEXT NOT NULL, "
        "metadata TEXT DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL)"
    )
    conn.execute("INSERT INTO documents VALUES ('old', 'manual', 'body', '{}', 1.0, 1.0)")
    conn.commit()
    conn.close()
    upgraded = SemanticMemoryPlugin(db_path=str(db))
    assert upgraded.write_memory("semantic", {"key": "old", "content": "again"})["version"] == 2
    assert upgraded.write_memory("semantic", {"key": "new", "content": "x"})["version"] == 1


@pytest.fixture(autouse=True)
def _host_environment():
    if not hostenv.installed():
        hostenv.install(os.environ)


def test_copy_dir_restore_refuses_a_ref_it_did_not_make(tmp_path: Path) -> None:
    root, decoy = tmp_path / "ws", tmp_path / "decoy"
    root.mkdir()
    decoy.mkdir()
    (root / "a.txt").write_text("mine")
    (decoy / "evil.txt").write_text("not yours")
    plugin = CopyDirRelatedState(root, tmp_path / "cache")
    for ref in (
        RelatedStateRef(plugin="copy_dir", fingerprint="", locator=str(decoy)),
        RelatedStateRef(plugin="copy_dir", fingerprint="f" * 64, locator=str(decoy), adapter="copy_dir"),
    ):
        with pytest.raises((ValueError, FileNotFoundError)):
            plugin.restore("s", ref)
        assert (root / "a.txt").read_text() == "mine" and not (root / "evil.txt").exists()


def test_copy_dir_restore_of_a_missing_snapshot_raises_and_keeps_the_workspace(tmp_path: Path) -> None:
    # kills: a silent return that lets the caller resume in a workspace that is not the saved one
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("mine")
    plugin = CopyDirRelatedState(root, tmp_path / "cache")
    ref = RelatedStateRef(plugin="copy_dir", fingerprint="a" * 64, adapter="copy_dir")
    with pytest.raises(FileNotFoundError, match="no saved copy"):
        plugin.restore("s", ref)
    assert (root / "a.txt").read_text() == "mine"


def test_copy_dir_files_with_shifted_names_and_contents_do_not_collide(tmp_path: Path) -> None:
    # kills: a hash of relpath+bytes with no delimiter: a="bc" and ab="c" were the same tree
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    (one / "a").write_text("bc")
    (two / "ab").write_text("c")
    cache = tmp_path / "cache"
    assert (
        CopyDirRelatedState(one, cache).capture("s").fingerprint
        != CopyDirRelatedState(two, cache).capture("s").fingerprint
    )


def test_copy_dir_empty_directories_are_part_of_the_state(tmp_path: Path) -> None:
    # kills: a capture that cannot tell a tree with an empty directory from one without
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("x")
    plugin = CopyDirRelatedState(root, tmp_path / "cache")
    without = plugin.capture("s")
    (root / "empty" / "deeper").mkdir(parents=True)
    with_dir = plugin.capture("s")
    assert with_dir.fingerprint != without.fingerprint
    plugin.restore("s", without)
    assert not (root / "empty").exists()
    plugin.restore("s", with_dir)
    assert (root / "empty" / "deeper").is_dir()


def test_copy_dir_a_failing_capture_keeps_the_copy_a_checkpoint_points_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # kills: rmtree(dest) before the new copy exists
    import shutil

    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("x")
    plugin = CopyDirRelatedState(root, tmp_path / "cache")
    ref = plugin.capture("s")

    def boom(*a: object, **k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copytree", boom)
    with pytest.raises(OSError, match="disk full"):
        plugin.capture("s")
    monkeypatch.undo()
    assert (Path(ref.locator) / "a.txt").read_text() == "x"
    assert [p.name for p in (tmp_path / "cache").iterdir()] == [ref.fingerprint]


def test_workdir_sandbox_sub_tasks_of_a_body_do_not_wait_for_it(tmp_path: Path) -> None:
    # kills: a deadlock when a body gathers sub-tools that call the sandbox too (the gate was held for the whole body)
    sb = WorkdirSandbox(tmp_path / "root")

    async def sub(n: int) -> int:
        async def leaf() -> int:
            return n

        return await sb.arun(leaf)

    async def body() -> list[int]:
        return list(await asyncio.gather(sub(1), sub(2), asyncio.to_thread(lambda: sb.run(lambda: 3))))

    async def go() -> list[int]:
        return await asyncio.wait_for(sb.arun(body), timeout=5)

    assert asyncio.run(go()) == [1, 2, 3]


def test_workdir_sandbox_does_not_block_the_loop_of_another_thread(tmp_path: Path) -> None:
    # kills: a thread lock held across an awaiting body that stalls the event loop of a second thread
    import threading
    import time

    sb = WorkdirSandbox(tmp_path / "root")
    inside, release, ticks = threading.Event(), threading.Event(), []

    def first() -> None:
        async def body() -> None:
            inside.set()
            while not release.is_set():
                await asyncio.sleep(0.005)

        asyncio.run(sb.arun(body))

    def second() -> None:
        async def ticker() -> None:
            async def noop() -> None:
                return None

            waiting = asyncio.ensure_future(sb.arun(noop))
            for _ in range(10):
                ticks.append(time.monotonic())  # the loop keeps running while the call waits its turn
                await asyncio.sleep(0.005)
            release.set()
            await waiting

        asyncio.run(ticker())

    t1 = threading.Thread(target=first)
    t1.start()
    assert inside.wait(5)
    t2 = threading.Thread(target=second)
    t2.start()
    t1.join(10)
    t2.join(10)
    assert not t1.is_alive() and not t2.is_alive() and len(ticks) == 10


def test_workdir_sandbox_sync_call_on_a_loop_thread_while_busy_says_so(tmp_path: Path) -> None:
    # kills: a sync call during a suspended async call that is neither excluded nor refused
    sb = WorkdirSandbox(tmp_path / "root")

    async def go() -> str:
        async def body() -> str:
            async def other() -> str:
                try:
                    sb.run(lambda: None)
                except RuntimeError as exc:
                    return str(exc)
                return "ran"

            return await asyncio.ensure_future(_outside(other))

        return await sb.arun(body)

    async def _outside(fn):  # a task whose context does not carry the marker
        return await asyncio.get_running_loop().create_task(fn(), context=_empty_context())

    def _empty_context():
        import contextvars

        return contextvars.Context()

    assert "use arun" in asyncio.run(go())
