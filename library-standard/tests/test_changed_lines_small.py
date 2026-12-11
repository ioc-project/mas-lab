#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Small behaviours of this change that no other test reaches: each test names what it would catch."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.lib import atomic_write
from mas.library.standard.plugins import checkpoint
from mas.library.standard.plugins.agentcomm import local_group
from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric
from mas.library.standard.plugins.context.summarizer import _call_view
from mas.library.standard.plugins.governance.budget import BudgetPlugin
from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
from mas.library.standard.plugins.observability.native_plugin import _plain
from mas.library.standard.plugins.related_state.copy_dir import CopyDirRelatedState
from mas.library.standard.plugins.sandbox.workdir import WorkdirSandbox
from mas.library.standard.plugins.tools.local import LocalToolProvider
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.state.accounting import record_usage

# ---- summarizer: how a tool call is shown ------------------------------------------------------------------------


def test_a_call_that_is_not_a_dict_is_shown_as_text_and_cut() -> None:
    # kills: a malformed call crashing the summary, or an unbounded line in it
    shown = _call_view("x" * 1000)
    assert shown == "x" * 200


def test_a_call_with_structured_arguments_shows_them_as_json() -> None:
    # kills: arguments printed as a python repr instead of json
    assert _call_view({"name": "get", "arguments": {"q": "é", "n": 1}}) == 'get({"q": "é", "n": 1})'


def test_arguments_that_cannot_be_dumped_are_shown_as_text() -> None:
    # kills: a self-referencing argument crashing the summary
    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic
    assert _call_view({"name": "loop", "arguments": cyclic}).startswith("loop({'self': {...}")


# ---- observability: plain data ------------------------------------------------------------------------------------


def test_plain_turns_sets_into_lists_and_marks_a_back_reference() -> None:
    # kills: a set written as a non-serialisable value, or a cycle sent into endless recursion
    assert _plain({"a": (1, 2), "b": frozenset({3})}) == {"a": [1, 2], "b": [3]}
    loop: list[Any] = [1]
    loop.append(loop)
    assert _plain(loop) == [1, "<circular>"]


# ---- checkpoint: a failed write leaves nothing behind ---------------------------------------------------------------


def test_a_failed_write_that_cannot_remove_its_temp_file_still_raises_the_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # kills: the cleanup error hiding the write error
    def boom(src: Any, dst: Any) -> None:
        raise RuntimeError("replace failed")

    def stuck(self: Path, *a: Any, **k: Any) -> None:
        raise OSError("cannot remove")

    monkeypatch.setattr(atomic_write.os, "replace", boom)
    monkeypatch.setattr(Path, "unlink", stuck)
    with pytest.raises(RuntimeError, match="replace failed"):
        checkpoint._write_atomic(tmp_path / "state.json", "{}")


# ---- budget: a token ceiling that responds -------------------------------------------------------------------------


def test_a_token_ceiling_in_respond_mode_answers_instead_of_ending_the_run() -> None:
    # kills: the refusal reason sent where the answer belongs, or the wrong text for the model-facing call
    config = KernelConfig()
    plugin = BudgetPlugin(max_tokens=10, on_exceeded="respond")
    record_usage(config, {"total_tokens": 10})
    assert plugin.admission_refusal("LLM_CALL", None, config=config) == "Budget exceeded: max tokens or cost reached."
    internal = plugin.admission_refusal("LLM_CALL", None, config=config, internal=True)
    assert internal == "LLM budget exceeded (max_tokens or max_cost_usd)"


# ---- memory: a store made before documents were versioned ----------------------------------------------------------


def test_a_store_without_the_version_column_gets_it(tmp_path: Path) -> None:
    # kills: an old database refusing to open, or losing its rows when the column is added
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE documents (id TEXT PRIMARY KEY, source TEXT NOT NULL, content TEXT NOT NULL,"
        " metadata TEXT DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL)"
    )
    conn.execute("INSERT INTO documents VALUES ('d1', 's', 'kept', '{}', 1.0, 1.0)")
    conn.commit()
    conn.close()
    plugin = SemanticMemoryPlugin(db_path=str(db))
    plugin._ensure_initialized()
    columns = {row[1] for row in plugin._conn.execute("PRAGMA table_info(documents)")}
    assert "version" in columns
    assert plugin._conn.execute("SELECT content, version FROM documents").fetchall() == [("kept", 1)]


# ---- copy_dir: leftovers of an earlier failed restore ---------------------------------------------------------------


def test_restore_clears_leftovers_of_an_earlier_attempt(tmp_path: Path) -> None:
    # kills: a stale staging directory polluting the restored workspace
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("saved")
    plugin = CopyDirRelatedState(ws, tmp_path / "cache")
    ref = plugin.capture("s")
    (ws / "a.txt").write_text("later")
    staged = tmp_path / "ws.mas-new"
    staged.mkdir()
    (staged / "stale.txt").write_text("stale")
    plugin.restore("s", ref)
    assert sorted(p.name for p in ws.iterdir()) == ["a.txt"]
    assert (ws / "a.txt").read_text() == "saved"
    assert not staged.exists()


# ---- workdir: a call nested in a call of the same task --------------------------------------------------------------


async def test_a_nested_async_call_in_the_same_task_does_not_wait_for_itself(tmp_path: Path) -> None:
    # kills: a deadlock when a sandboxed body calls the sandbox again
    sandbox = WorkdirSandbox(tmp_path / "root")

    async def inner() -> str:
        return "inner"

    async def outer() -> str:
        return "outer+" + await sandbox.arun(inner)

    assert await sandbox.arun(outer) == "outer+inner"


# ---- local tools: a timeout hint that raises -------------------------------------------------------------------


def test_a_tool_whose_timeout_hint_raises_has_no_limit() -> None:
    # kills: a broken hint crashing every call of the tool
    class Tool:
        def on_collect_tools(self, **_: Any) -> list[dict[str, Any]]:
            return [{"name": "t", "description": "d", "parameters": {"type": "object", "properties": {}}}]

        def get_timeout_seconds(self) -> float:
            raise RuntimeError("no hint")

    provider = LocalToolProvider()
    provider._add_instance(Tool(), {"name": "t"})
    assert provider.tool_timeout_s("t") is None


# ---- local group: ids ------------------------------------------------------------------------------------------------


async def test_only_the_newest_message_ids_are_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    # kills: the table of seen ids growing without bound
    monkeypatch.setattr(local_group, "SEEN_LIMIT", 2)
    comm = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=LocalGroupFabric())

    async def run() -> str:
        return "ok"

    for n in range(3):
        await comm._once(("s", "x", f"m{n}"), run)
    assert list(comm._taken) == [("s", "x", "m1"), ("s", "x", "m2")]


async def test_a_request_with_no_id_is_answered_every_time() -> None:
    # kills: requests without an id being deduplicated against each other
    fabric = LocalGroupFabric()
    calls: list[str] = []

    async def handler(task: str, **_kw: Any) -> str:
        calls.append(task)
        return f"ack {len(calls)}"

    comm = LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=handler)
    first = await comm._areceive_request({"task": "same", "sender": "a"})
    second = await comm._areceive_request({"task": "same", "sender": "a"})
    assert (first, second) == ("ack 1", "ack 2")
