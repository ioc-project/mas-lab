#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tool routes of the live engine seen from library-standard: owners, stamps, fallback, previews."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.plugins.engine.live import _ToolDestRouter
from mas.library.standard.plugins.layers.fallback import FallbackLayer
from mas.runtime.layers.call import CALL, announce, tool_call_of
from mas.runtime.registry import tool_routes
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn


class _Leaf:
    def __init__(self, name: str, fail: ClassifiedFailure | None = None) -> None:
        self.name, self.fail, self.calls = name, fail, 0

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return EngineIoReturn(correlation_id=io.correlation_id, response_kind="TOOL_RESULT", text=self.name)

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return ""


def _fail(sent: bool) -> ClassifiedFailure:
    exc = ClassifiedFailure("down", failure_class=FailureClass.UNAVAILABLE)
    exc.sent = sent
    return exc


class _Provider:
    generation = 1

    def advertised_names_by_provider(self) -> dict[str, tuple[str, ...]]:
        return {"b": ("x",)}


def _router(a: _Leaf, b: _Leaf, *, fall_back: bool) -> _ToolDestRouter:
    engine = SimpleNamespace(
        tool_provider=_Provider(),
        ctx=None,
        _in_flight=lambda: SimpleNamespace(name="x"),
        _pending_tools_by_cid={},
        _pending_tool="x",
    )
    servers = {"a": {"tools": ["x"]}, "b": {"tools": "*"}}
    return _ToolDestRouter(engine, {"a": a, "b": b}, servers, _Leaf("raw"), fall_back=fall_back)  # type: ignore[arg-type]


async def _call(stack: Any) -> EngineIoReturn:
    token = announce(tool_call_of("x", {}, owner=0, cid=1))
    try:
        return await stack.ainvoke(InvokeEngineIo(correlation_id=1, op="TOOL_CALL"))
    finally:
        CALL.reset(token)


async def test_default_goes_to_the_head_route_and_stamps_it() -> None:
    a, b = _Leaf("a"), _Leaf("b")
    router = _router(a, b, fall_back=False)
    ret = await _call(router)
    assert ret.text == "a"
    (stamp,) = ret.cache_events
    assert stamp["route"] == "a" and stamp["version"] == router.owners().version != ""


async def test_default_never_moves_on_after_a_failure() -> None:
    a, b = _Leaf("a", _fail(sent=False)), _Leaf("b")
    with pytest.raises(ClassifiedFailure):
        await _call(_router(a, b, fall_back=False))
    assert b.calls == 0


async def test_owners_are_built_once_until_the_registry_table_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    built = []
    real = tool_routes.ToolOwners.__init__

    def counting(self: Any, providers: Any) -> None:
        built.append(1)
        real(self, providers)

    monkeypatch.setattr(tool_routes.ToolOwners, "__init__", counting)
    router = _router(_Leaf("a"), _Leaf("b"), fall_back=False)
    for _ in range(5):
        await _call(router)
    assert len(built) == 1
    router.engine.tool_provider.generation = 2
    await _call(router)
    assert len(built) == 2


async def test_fallback_runs_the_next_route_when_the_request_never_left() -> None:
    a, b = _Leaf("a", _fail(sent=False)), _Leaf("b")
    ret = await _call(FallbackLayer.wrap(_router(a, b, fall_back=True)))
    assert ret.text == "b"
    assert [e.get("route") for e in ret.cache_events if e["layer"] == "route"] == ["b"]
    assert any(e["layer"] == "fallback" and e["route"] == "a" for e in ret.cache_events)


async def test_a_tool_that_may_not_repeat_never_runs_on_two_routes_once_sent() -> None:
    a, b = _Leaf("a", _fail(sent=True)), _Leaf("b")
    with pytest.raises(ClassifiedFailure):
        await _call(FallbackLayer.wrap(_router(a, b, fall_back=True)))
    assert (a.calls, b.calls) == (1, 0)


async def test_an_idempotent_tool_goes_to_the_next_route_even_after_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mas.runtime.layers.target.tool_is_idempotent", lambda tool, spec: True)
    a, b = _Leaf("a", _fail(sent=True)), _Leaf("b")
    ret = await _call(FallbackLayer.wrap(_router(a, b, fall_back=True)))
    assert ret.text == "b"


async def test_pending_tool_name_falls_back_to_the_correlation_table_then_the_scalar() -> None:
    router = _router(_Leaf("a"), _Leaf("b"), fall_back=False)
    router.engine._in_flight = lambda: None
    router.engine._pending_tools_by_cid = {7: ("x", None)}
    assert router._pending_name(7) == "x"
    router.engine._pending_tools_by_cid = {7: (None, None)}
    assert router._pending_name(7) == ""
    router.engine._pending_tool = "y"
    assert router._pending_name(99) == "y"


async def test_unowned_tool_goes_to_the_fallback_without_a_stamp() -> None:
    a, b = _Leaf("a"), _Leaf("b")
    router = _router(a, b, fall_back=False)
    router.engine._in_flight = lambda: SimpleNamespace(name="")
    ret = await router.ainvoke(InvokeEngineIo(correlation_id=1, op="TOOL_CALL"))
    assert ret.text == "raw" and ret.cache_events == []
    assert (a.calls, b.calls) == (0, 0)


async def test_system_tool_names_are_not_advertised_by_a_server() -> None:
    router = _router(_Leaf("a"), _Leaf("b"), fall_back=False)
    router.engine.tool_provider = SimpleNamespace(
        generation=1, advertised_names_by_provider=lambda: {"b": ("x", "", "spawn_agent"), " ": ("z",), "c": ()}
    )
    from mas.runtime.registry.tool_routes import SYSTEM_TOOL_NAMES

    advertised = router._advertised_by_server()
    assert advertised == {"b": tuple(n for n in ("x", "spawn_agent") if n not in SYSTEM_TOOL_NAMES)}
    router.engine.tool_provider = None
    assert router._advertised_by_server() == {}


async def test_the_router_context_is_only_visible_with_a_fallback_layer() -> None:
    plain = _router(_Leaf("a"), _Leaf("b"), fall_back=False)
    plain.engine.ctx = "CTX"
    assert plain.ctx is None
    falling = _router(_Leaf("a"), _Leaf("b"), fall_back=True)
    falling.engine.ctx = "CTX"
    assert falling.ctx == "CTX"


async def test_previews_follow_the_owner_of_the_pending_tool() -> None:
    class Leaf(_Leaf):
        async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
            return f"{self.name}:{op}:{correlation_id}"

    router = _router(Leaf("a"), Leaf("b"), fall_back=True)
    assert await router.aexchange_preview("OP", correlation_id=3) == "a:OP:3"
    leaf = router._leaf("b")
    assert await leaf.aexchange_preview("OP", correlation_id=4) == "b:OP:4"
    ghost = router._leaf("ghost")
    assert await ghost.aexchange_preview("OP") == ""  # no such server: the raw dispatch answers


async def test_a_route_leaf_without_a_call_still_runs_its_server() -> None:
    a, b = _Leaf("a"), _Leaf("b")
    router = _router(a, b, fall_back=True)
    ret = await router._leaf("b").ainvoke(InvokeEngineIo(correlation_id=2, op="TOOL_CALL"))
    assert ret.text == "b" and ret.cache_events[0]["route"] == "b"
    ghost = await router._leaf("ghost").ainvoke(InvokeEngineIo(correlation_id=2, op="TOOL_CALL"))
    assert ghost.text == "raw"
