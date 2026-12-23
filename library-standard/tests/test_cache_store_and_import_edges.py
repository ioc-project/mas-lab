#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Cache stores and the tool-trace importer: each skip reason, each store layout."""

from __future__ import annotations

import json
from pathlib import Path

from mas.library.standard.lib.call_cache import DirCacheStore, JsonFileCacheStore, open_cache_store
from mas.library.standard.lib.tool_cache_import import (
    import_tool_traces,
    iter_trace_files,
    run_completed,
)

V1 = {"cache_fingerprint": lambda: "v:1"}


class _Hooks:
    def __init__(self, hooks: dict[str, dict]) -> None:
        self.hooks = hooks

    def tool_hook(self, tool: str, hook: str):
        return self.hooks.get(tool, {}).get(hook)


def _run(root: Path, *, end_extra: dict | None = None, result: str | None = '{"status": "ok"}') -> Path:
    run = root / "run1"
    (run / "traces").mkdir(parents=True)
    if result is not None:
        (run / "result.json").write_text(result)
    start = {"kind": "tool_call_start", "call_id": "c1", "tool_name": "get", "arguments": {"id": 1}, "timestamp": 1.0}
    end = {
        "kind": "tool_call_end",
        "call_id": "c1",
        "tool_name": "get",
        "output": "answer",
        "timestamp": 2.0,
        "tool_fingerprint": "v:1",
        **(end_extra or {}),
    }
    path = run / "traces" / "events.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in (start, end)) + "\n")
    return path


def _imported(root: Path, hooks: dict, **kwargs) -> dict:
    report = import_tool_traces(root, cache_dir=root / "cache", hooks=_Hooks(hooks), **kwargs)
    return dict(report.counts)


def test_dir_store_put_get_delete_and_list(tmp_path: Path) -> None:
    store = DirCacheStore(tmp_path / "d", layer="x")
    assert list(store.entries()) == [] and store.get("abc") is None and store.delete("abc") is False
    store.put("abcdef", {"text": "t"}, material={"m": 1})
    assert store.get("abcdef") == {"text": "t"}
    (entry,) = list(store.entries())
    assert (entry.key, entry.layer, entry.material) == ("abcdef", "x", {"m": 1})
    (tmp_path / "d" / "ab" / "bad.json").write_text("not json")
    assert len(list(store.entries())) == 1
    assert store.delete("abcdef") is True and store.get("abcdef") is None


def test_json_store_put_get_delete_and_list(tmp_path: Path) -> None:
    store = JsonFileCacheStore(tmp_path / "c.json", layer="llm")
    assert store.get("k") is None and store.delete("k") is False
    store.put("k", "v")
    again = JsonFileCacheStore(tmp_path / "c.json")
    assert again.get("k") == "v"
    (entry,) = list(again.entries())
    assert (entry.key, entry.value) == ("k", "v")
    assert again.delete("k") is True and list(again.entries()) == []


def test_the_store_kind_follows_the_location(tmp_path: Path) -> None:
    (tmp_path / "dir").mkdir()
    assert isinstance(open_cache_store(tmp_path / "dir"), DirCacheStore)
    assert isinstance(open_cache_store(tmp_path / "new"), DirCacheStore)
    assert isinstance(open_cache_store(tmp_path / "f.json"), JsonFileCacheStore)


def test_a_single_trace_file_is_a_source_and_a_broken_result_is_not_complete(tmp_path: Path) -> None:
    path = _run(tmp_path)
    assert list(iter_trace_files(path)) == [path]
    assert run_completed(path) is True
    (path.parent.parent / "result.json").write_text("{broken")
    assert run_completed(path) is False
    (path.parent.parent / "result.json").unlink()
    assert run_completed(path) is False


def test_each_reason_a_call_is_skipped_is_reported(tmp_path: Path) -> None:
    cases = {
        "tool not in the given manifests": ({}, {}),
        "destructive tool": ({"get": {**V1, "is_destructive": lambda: True}}, {}),
        "cache_key raised": ({"get": {**V1, "cache_key": lambda **_: 1 / 0}}, {}),
        "cache_key returned None": ({"get": {**V1, "cache_key": lambda **_: None}}, {}),
        "may_cache_result raised": ({"get": {**V1, "may_cache_result": lambda *_a, **_k: 1 / 0}}, {}),
        "uncacheable result": ({"get": {**V1, "may_cache_result": lambda *_a, **_k: False}}, {}),
        "already a cache hit": ({"get": V1}, {"cache_status": "hit"}),
    }
    for reason, (hooks, extra) in cases.items():
        root = tmp_path / reason.replace(" ", "-")
        _run(root, end_extra=extra)
        counts = _imported(root, hooks)
        assert counts == {("get", reason): 1}, (reason, counts)


def test_patterns_filters_and_repeats(tmp_path: Path) -> None:
    _run(tmp_path / "a")
    assert _imported(tmp_path / "a", {"get": V1}, uncacheable_patterns=["answ"]) == {("get", "uncacheable result"): 1}
    assert _imported(tmp_path / "a", {"get": V1}, tools=["other"]) == {}
    _run(tmp_path / "b", result=None)
    assert _imported(tmp_path / "b", {"get": V1}) == {("get", "run incomplete or failed"): 1}
    _run(tmp_path / "c")
    assert _imported(tmp_path / "c", {"get": V1}) == {("get", "imported"): 1}
    assert _imported(tmp_path / "c", {"get": V1}) == {("get", "already cached"): 1}
