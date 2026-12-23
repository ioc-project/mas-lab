#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tool loop guard: steer a repeated call, then stop the turn."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from _tool_call_fakes import VERSIONED, FakeToolBody, tool_call
from mas.library.standard.plugins.infra.tool_cache import ToolCacheLayer
from mas.library.standard.plugins.infra.tool_loop_guard import (
    TOOL_LOOP_CODE,
    ToolLoopGuardLayer,
    tool_call_signature,
)
from mas.runtime.schema.egress import InvokeEngineIo


def _guard(body, **params):
    return ToolLoopGuardLayer.wrap(body, params)


async def _call(layer, name: str = "search", arguments: dict | None = None, call: int = 1):
    with tool_call(name, {"q": "a"} if arguments is None else arguments, call) as io:
        return await layer.ainvoke(io)


async def test_a_repeated_call_gets_a_note_from_the_threshold_on() -> None:
    body = FakeToolBody({"search": "[]"})
    layer = _guard(body, repeat_threshold=3, stop_after=0)
    texts = [(await _call(layer, call=i)).text for i in range(1, 5)]
    assert texts[:2] == ["[]", "[]"]
    assert "[loop guard]" in texts[2] and "search" in texts[2] and "3 times in a row" in texts[2]
    assert texts[2].startswith("[]\n\n") and '"q": "a"' in texts[2]
    assert "4 times" in texts[3]
    assert len(body.runs) == 4  # the guard never stops a call it only steers


async def test_other_arguments_start_the_count_again() -> None:
    layer = _guard(FakeToolBody(), repeat_threshold=2, stop_after=0)
    await _call(layer, arguments={"q": "a"}, call=1)
    assert "[loop guard]" not in (await _call(layer, arguments={"q": "b"}, call=2)).text
    assert "[loop guard]" in (await _call(layer, arguments={"q": "b"}, call=3)).text
    assert "[loop guard]" not in (await _call(layer, arguments={"q": "a"}, call=4)).text


async def test_the_call_is_refused_and_the_turn_ends_from_the_stop_threshold_on() -> None:
    body = FakeToolBody()
    layer = _guard(body, repeat_threshold=0, stop_after=3)
    for i in range(1, 3):
        assert (await _call(layer, call=i)).response_kind == "TOOL_RESULT"
    for i in (3, 4):  # the model keeps asking for the same call
        ret = await _call(layer, call=i)
        assert ret.response_kind == "ERROR" and ret.next_step == "STOP" and ret.failure_class == "application"
        assert ret.failure_code == TOOL_LOOP_CODE and ret.text.startswith(TOOL_LOOP_CODE)
    assert len(body.runs) == 2  # the refused calls did not run
    assert (await _call(layer, arguments={"q": "other"}, call=5)).response_kind == "TOOL_RESULT"


async def test_a_window_counts_calls_that_alternate() -> None:
    layer = _guard(FakeToolBody(), repeat_threshold=3, stop_after=0, window=10)
    texts = [(await _call(layer, arguments={"q": q}, call=i)).text for i, q in enumerate("ababa", 1)]
    assert "[loop guard]" not in "".join(texts[:4])
    assert "3 times in the last 10 calls" in texts[4]


async def test_ignored_arguments_do_not_make_a_repeated_call_look_new() -> None:
    layer = _guard(FakeToolBody(), repeat_threshold=3, stop_after=0, ignore_args=["label"])
    texts = [(await _call(layer, arguments={"q": "a", "label": f"v{i}"}, call=i)).text for i in range(1, 4)]
    assert "[loop guard]" in texts[2]


async def test_a_call_the_cache_answers_still_counts(tmp_path: Path) -> None:
    body = FakeToolBody({"search": "[]"}, hooks={"search": VERSIONED})
    cache = ToolCacheLayer.wrap(body, {"cache_dir": str(tmp_path / "c")})
    layer = _guard(cache, repeat_threshold=2, stop_after=0)
    await _call(layer, call=1)
    ret = await _call(layer, call=2)
    assert len(body.runs) == 1 and "[loop guard]" in ret.text and "2 times" in ret.text


async def test_the_counts_must_be_whole_numbers() -> None:
    for bad in ({"window": -1}, {"stop_after": True}, {"repeat_threshold": "3"}):
        with pytest.raises(ValueError, match="tool_loop_guard"):
            _guard(FakeToolBody(), **bad)


async def test_a_window_forgets_the_oldest_calls() -> None:
    layer = _guard(FakeToolBody(), repeat_threshold=3, stop_after=0, window=2)
    texts = [(await _call(layer, call=i)).text for i in range(1, 5)]
    assert "[loop guard]" not in "".join(texts)  # never more than 2 of the same call in the last 2


async def test_a_call_of_another_kind_passes_through() -> None:
    body = FakeToolBody()
    layer = _guard(body, repeat_threshold=1, stop_after=1)
    with tool_call("search", {"q": "a"}, 1):
        for _ in range(3):
            ret = await layer.ainvoke(InvokeEngineIo(op="LLM_CALL", correlation_id=1))
    assert ret.response_kind == "TOOL_RESULT" and "[loop guard]" not in ret.text


async def test_the_call_kinds_can_be_set_when_wrapping() -> None:
    assert ToolLoopGuardLayer.wrap(FakeToolBody(), {}, call_kinds=("tool", "llm")).call_kinds == ("tool", "llm")


async def test_the_preview_names_the_layer() -> None:
    layer = _guard(FakeToolBody())
    assert await layer.aexchange_preview("TOOL_CALL") == "[tool_loop_guard]"


def test_arguments_that_cannot_be_serialised_still_have_a_signature() -> None:
    class Odd:
        def __repr__(self) -> str:
            return "odd"

    class Bad(dict):
        def items(self):
            raise TypeError("no")

    assert tool_call_signature("t", {"x": Odd()}).startswith("t")
    assert "Bad" in tool_call_signature("t", Bad(x=1)) or tool_call_signature("t", Bad(x=1)).startswith("t")


async def test_each_step_is_a_control_event() -> None:
    seen: list[dict] = []
    body = FakeToolBody()
    body.ctx = SimpleNamespace(
        agent_id="a1", observability=SimpleNamespace(record_control=lambda **kw: seen.append(kw))
    )
    layer = _guard(body, repeat_threshold=2, stop_after=3)
    for i in (1, 2, 3):
        await _call(layer, call=i)
    assert [e["control_kind"] for e in seen] == ["steer", "abort"]
    assert seen[1]["denied"] is True and seen[0]["agent_id"] == "a1"


async def test_a_failing_recorder_never_breaks_the_call() -> None:
    def boom(**_kw):
        raise RuntimeError("recorder down")

    body = FakeToolBody()
    body.ctx = SimpleNamespace(agent_id="a1", observability=SimpleNamespace(record_control=boom))
    layer = _guard(body, repeat_threshold=2, stop_after=0)
    await _call(layer, call=1)
    assert "[loop guard]" in (await _call(layer, call=2)).text
