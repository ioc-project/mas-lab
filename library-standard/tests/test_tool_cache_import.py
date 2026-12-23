#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Seeding a tool cache from the traces of earlier runs, and the store's multi-process guarantees."""

from __future__ import annotations

import json
import multiprocessing
from pathlib import Path

from _tool_call_fakes import FakeToolBody, tool_call
from mas.library.standard.lib.call_cache import DirCacheStore
from mas.library.standard.lib.tool_cache_import import cached_calls_in_run, import_tool_traces
from mas.library.standard.plugins.infra.tool_cache import ToolCacheLayer


class _Hooks:
    def __init__(self, hooks: dict[str, dict]) -> None:
        self.hooks = hooks

    def tool_hook(self, tool: str, hook: str):
        return self.hooks.get(tool, {}).get(hook)


V1 = {"cache_fingerprint": lambda: "v:1"}


def _trace(
    root: Path, *, status: str = "ok", fingerprint: str | None = "v:1", failure: str = "", tool: str = "get"
) -> Path:
    run = root / "run1"
    (run / "traces").mkdir(parents=True)
    (run / "result.json").write_text(json.dumps({"status": status}))
    start = {"kind": "tool_call_start", "call_id": "c1", "tool_name": tool, "arguments": {"id": 7}, "timestamp": 10.0}
    end = {"kind": "tool_call_end", "call_id": "c1", "tool_name": tool, "output": "answer", "timestamp": 10.5}
    if fingerprint:
        end["tool_fingerprint"] = fingerprint
    if failure:
        end["failure_code"] = failure
    path = run / "traces" / "events.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in (start, end)) + "\n")
    return path


async def test_a_trace_seeds_the_cache_and_the_live_call_then_hits(tmp_path: Path) -> None:
    _trace(tmp_path / "results")
    report = import_tool_traces(tmp_path / "results", cache_dir=tmp_path / "c", hooks=_Hooks({"get": V1}))
    assert report.imported == 1
    body = FakeToolBody({"get": "live"}, {"get": V1})
    layer = ToolCacheLayer.wrap(body, {"cache_dir": str(tmp_path / "c")}, call_kinds=("tool",))
    with tool_call("get", {"id": 7}) as io:
        ret = await layer.ainvoke(io)
    assert ret.cache_status == "hit" and ret.text == "answer" and body.runs == []
    (entry,) = list(DirCacheStore(tmp_path / "c").entries())
    assert entry.value["elapsed_ms"] == 500.0


def test_what_the_live_rule_would_not_store_is_not_imported(tmp_path: Path) -> None:
    hooks = _Hooks({"get": V1})
    for name, kwargs in {
        "failed run": {"status": "error"},
        "failed call": {"failure": "TOOL_ERROR"},
        "other version": {"fingerprint": "v:2"},
        "no version": {"fingerprint": None},
    }.items():
        root = tmp_path / name.replace(" ", "-")
        _trace(root, **kwargs)
        assert import_tool_traces(root, cache_dir=root / "c", hooks=hooks).imported == 0, name


def test_assume_version_takes_an_unversioned_trace(tmp_path: Path) -> None:
    _trace(tmp_path / "r", fingerprint=None)
    hooks = _Hooks({"get": V1})
    assert (
        import_tool_traces(tmp_path / "r", cache_dir=tmp_path / "c", hooks=hooks, assume_versions={"get": "9"}).imported
        == 0
    )
    assert (
        import_tool_traces(tmp_path / "r", cache_dir=tmp_path / "c", hooks=hooks, assume_versions={"get": "1"}).imported
        == 1
    )


def test_dry_run_writes_nothing_and_hits_are_listed(tmp_path: Path) -> None:
    _trace(tmp_path / "r")
    hooks = _Hooks({"get": V1})
    dry = import_tool_traces(tmp_path / "r", cache_dir=tmp_path / "c", hooks=hooks, dry_run=True)
    assert dry.imported == 1 and not (tmp_path / "c").exists()
    import_tool_traces(tmp_path / "r", cache_dir=tmp_path / "c", hooks=hooks)
    (row,) = cached_calls_in_run(tmp_path / "r", cache_dir=tmp_path / "c", hooks=hooks)
    assert (row["tool"], row["trace_elapsed_ms"], row["cached_elapsed_ms"]) == ("get", 500.0, 500.0)


def _write(root: str, n: int) -> None:
    store = DirCacheStore(root)
    for i in range(40):
        store.put("ab" + "0" * 60 + f"{i % 4:02d}", {"text": "x" * 5000, "writer": n})


def test_parallel_writers_never_leave_a_partial_entry(tmp_path: Path) -> None:
    procs = [multiprocessing.Process(target=_write, args=(str(tmp_path / "c"), n)) for n in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    entries = list(DirCacheStore(tmp_path / "c").entries())
    assert len(entries) == 4 and all(len(e.value["text"]) == 5000 for e in entries)
    assert not list((tmp_path / "c").rglob("*.tmp"))
