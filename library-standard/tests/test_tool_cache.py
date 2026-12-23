#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from pathlib import Path

import pytest
from _tool_call_fakes import VERSIONED, FakeToolBody, tool_call
from mas.library.standard.plugins.infra.tool_cache import ToolCacheLayer
from mas.runtime.reliability.classes import ClassifiedFailure
from mas.runtime.schema.ingress import EngineIoReturn


def _layer(tmp_path: Path, body: FakeToolBody, **params):
    return ToolCacheLayer.wrap(body, {"cache_dir": str(tmp_path / "c"), **params}, call_kinds=("tool",))


async def _call(layer, name: str, arguments: dict | None = None, call: int = 1) -> EngineIoReturn:
    with tool_call(name, arguments, call) as io:
        return await layer.ainvoke(io)


async def test_second_identical_call_is_served_from_the_cache(tmp_path: Path) -> None:
    body = FakeToolBody({"get": "A"}, {"get": VERSIONED})
    layer = _layer(tmp_path, body)
    first = await _call(layer, "get", {"id": 1})
    second = await _call(layer, "get", {"id": 1})
    assert (first.cache_status, second.cache_status) == ("miss", "hit")
    assert (first.text, second.text) == ("A", "A")
    assert len(body.runs) == 1
    assert second.tool_fingerprint == "v:1"
    await _call(layer, "get", {"id": 2})
    assert len(body.runs) == 2  # other arguments, other entry


async def test_another_cache_version_is_a_miss(tmp_path: Path) -> None:
    first = FakeToolBody({"get": "A"}, {"get": VERSIONED})
    await _call(_layer(tmp_path, first), "get")
    bumped = FakeToolBody({"get": "B"}, {"get": {"cache_fingerprint": lambda: "v:2"}})
    ret = await _call(_layer(tmp_path, bumped), "get")
    assert ret.text == "B" and ret.cache_status == "miss"


async def test_entries_are_shared_through_the_directory(tmp_path: Path) -> None:
    await _call(_layer(tmp_path, FakeToolBody({"get": "A"}, {"get": VERSIONED})), "get")
    other = FakeToolBody({"get": "B"}, {"get": VERSIONED})
    ret = await _call(_layer(tmp_path, other), "get")
    assert ret.text == "A" and other.runs == []


@pytest.mark.parametrize(
    "hooks",
    [
        {},  # no versioning hook: never cached
        {"cache_fingerprint": lambda: ""},  # unversioned tool
        {**VERSIONED, "cache_key": lambda **_: None},  # the tool skips this call
        {**VERSIONED, "is_destructive": lambda: True},
    ],
)
async def test_calls_the_cache_may_not_serve_always_run(tmp_path: Path, hooks) -> None:
    body = FakeToolBody({"get": "A"}, {"get": hooks})
    layer = _layer(tmp_path, body)
    await _call(layer, "get")
    ret = await _call(layer, "get")
    assert len(body.runs) == 2 and ret.cache_status is None


async def test_cache_key_replaces_volatile_arguments(tmp_path: Path) -> None:
    hooks = {"read": {**VERSIONED, "cache_key": lambda **a: {"name": a["handle"].split("/")[-1]}}}
    body = FakeToolBody({"read": "text"}, hooks)
    layer = _layer(tmp_path, body)
    await _call(layer, "read", {"handle": "/run1/file.txt"})
    ret = await _call(layer, "read", {"handle": "/run2/file.txt"})
    assert ret.cache_status == "hit" and len(body.runs) == 1


async def test_failures_and_rejected_results_are_never_stored(tmp_path: Path) -> None:
    failed = EngineIoReturn(
        correlation_id=1, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="boom", failure_code="TOOL_ERROR"
    )
    hooks = {"bad": VERSIONED, "busy": {**VERSIONED, "may_cache_result": lambda r, **_: "unavailable" not in r}}
    body = FakeToolBody({"bad": failed, "busy": "backend unavailable"}, hooks)
    layer = _layer(tmp_path, body, uncacheable_patterns=["^secret"])
    for name in ("bad", "busy"):
        await _call(layer, name)
        await _call(layer, name)
    assert [n for n, _ in body.runs] == ["bad", "bad", "busy", "busy"]
    body.results["pat"], body.hooks["pat"] = "secret value", VERSIONED
    await _call(layer, "pat")
    await _call(layer, "pat")
    assert [n for n, _ in body.runs].count("pat") == 2


async def test_delegation_and_send_are_excluded_by_default(tmp_path: Path) -> None:
    body = FakeToolBody({}, {"delegate_to_b": VERSIONED, "send": VERSIONED})
    layer = _layer(tmp_path, body)
    for name in ("delegate_to_b", "send"):
        await _call(layer, name)
        await _call(layer, name)
    assert len(body.runs) == 4
    listed = _layer(tmp_path, body, exclude=[], tools=["send"])
    await _call(listed, "send")
    assert (await _call(listed, "send")).cache_status == "hit"


async def test_replay_only_refuses_a_call_it_holds_no_answer_for(tmp_path: Path) -> None:
    body = FakeToolBody({"get": "A"}, {"get": VERSIONED})
    with pytest.raises(ClassifiedFailure) as raised:
        await _call(_layer(tmp_path, body, raise_on_miss=True), "get")
    assert raised.value.code == "CACHE_MISS" and body.runs == []


async def test_read_only_never_writes(tmp_path: Path) -> None:
    body = FakeToolBody({"get": "A"}, {"get": VERSIONED})
    layer = _layer(tmp_path, body, allow_write=False)
    await _call(layer, "get")
    await _call(layer, "get")
    assert len(body.runs) == 2 and not list((tmp_path / "c").glob("??/*.json"))


async def test_repeat_note_goes_on_a_repeated_call_only(tmp_path: Path) -> None:
    body = FakeToolBody({"get": json.dumps({"v": 1}), "txt": "plain"}, {"get": VERSIONED, "txt": VERSIONED})
    layer = _layer(tmp_path, body, repeat_note="{tool} again ({count})")
    assert "note" not in json.loads((await _call(layer, "get")).text)
    assert json.loads((await _call(layer, "get")).text)["note"] == "get again (1)"
    assert json.loads((await _call(layer, "get")).text)["note"] == "get again (2)"
    await _call(layer, "txt")
    assert (await _call(layer, "txt")).text.endswith("txt again (1)")


async def test_entry_keeps_the_real_calls_timing(tmp_path: Path) -> None:
    body = FakeToolBody({"get": "A"}, {"get": VERSIONED})
    layer = _layer(tmp_path, body)
    await _call(layer, "get")
    (entry,) = list(layer._store.entries())
    assert {"started_at", "ended_at", "elapsed_ms"} <= set(entry.value)
    assert entry.material["tool"] == "get" and entry.layer == "infra_tool_cache"


def test_a_tool_opts_in_by_declaring_a_cache_version() -> None:
    from mas.runtime.contracts.tool_contract import ToolContract

    class Plain(ToolContract):
        pass

    class Versioned(ToolContract):
        cache_version = "3"

    assert Plain().cache_fingerprint() == ""  # said nothing: never cached
    assert Versioned().cache_fingerprint() == "v:3"
