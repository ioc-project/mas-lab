#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The engine conformance kit.

An engine runs the model and tool calls the kernel asks for. It answers every call with exactly one return that
carries the call's id, and a failure is an ERROR return, not an exception. It declares what else it does in
``capabilities``, honestly both ways: a capability it declares is there (``llm`` has ``describe`` and
``aexchange_snapshot``, ``tools`` the attributes the host binds, ``summarize`` the completion, ``budget`` the
registry slot), and one it does not declare is not. ``describe`` is pure, and ``reset_turn_state`` takes it back to
how it answered when new.

Run it from the command line, ``mas-ctl verify --plugin engine simulated``, or in pytest::

    class TestMyEngine(EngineConformance):
        make = staticmethod(lambda: MyEngine())
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mas.runtime.contracts.engine import CAPABILITIES, CallDescription
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()

_NEEDS = {
    "llm": ("describe", "aexchange_snapshot"),
    "tools": ("tool_provider", "engine_tool_contracts", "delegation", "manifest_dir"),
    "summarize": ("asummarize_messages",),
    "budget": ("kernel_config",),
}


@dataclass
class EngineSubject:
    make: Callable[..., Any]
    name: str

    def engine(self) -> Any:
        return self.make()


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _io(cid: int, op: str) -> InvokeEngineIo:
    return InvokeEngineIo(correlation_id=cid, op=op)  # type: ignore[arg-type]


def _caps(engine: Any) -> frozenset[str]:
    return engine.capabilities


@invariant("EN-01", "It declares its capabilities as a frozenset of known names.")
def _declares(s: EngineSubject) -> None:
    caps = _caps(s.engine())
    assert isinstance(caps, frozenset), f"capabilities is a {type(caps).__name__}, not a frozenset"
    assert caps <= CAPABILITIES, f"unknown capabilities {sorted(caps - CAPABILITIES)}"


@invariant("EN-02", "Capabilities are honest both ways: one declared is there, one not declared is not.")
def _honest(s: EngineSubject) -> None:
    engine = s.engine()
    caps = _caps(engine)
    for capability, names in _NEEDS.items():
        for name in names:
            has = hasattr(engine, name)
            if capability in caps:
                assert has, f"it declares {capability!r} and has no {name!r}"
            else:
                assert not has, f"it has {name!r} and does not declare {capability!r}"


@invariant("EN-03", "Every call is answered with exactly one return that carries the call's id, and none raises.")
def _one_return(s: EngineSubject) -> None:
    engine = s.engine()
    for cid, op in enumerate(("LLM_CALL", "TOOL_CALL"), start=1):
        try:
            got = _run(engine.ainvoke(_io(cid, op)))
        except Exception as exc:
            raise AssertionError(f"{op} raised {type(exc).__name__}: {exc}") from exc
        assert isinstance(got, EngineIoReturn), f"{op} answered {type(got).__name__}"
        assert got.correlation_id == cid, f"{op} answered the id {got.correlation_id}, not {cid}"


@invariant("EN-04", "An ERROR return says why, in its text.")
def _error_says_why(s: EngineSubject) -> None:
    engine = s.engine()
    for cid, op in ((9, "MEMORY_OP"), (10, "TRANSPORT_MSG")):
        got = _run(engine.ainvoke(_io(cid, op)))
        assert isinstance(got, EngineIoReturn) and got.correlation_id == cid, f"{op} got no return of its own"
        if got.response_kind == "ERROR":
            assert (got.text or "").strip(), f"the ERROR return of {op} has no text"


@invariant("EN-05", "describe() is pure: the same twice, typed, and unchanged by a call.")
def _describe(s: EngineSubject) -> None:
    engine = s.engine()
    if "llm" not in _caps(engine):
        return
    first, second = engine.describe(), engine.describe()
    assert isinstance(first, CallDescription), f"describe() answered {type(first).__name__}"
    assert first == second, "describe() changed between two reads"
    assert isinstance(first.model, str), "the model is not a string"
    for name in ("max_tokens", "temperature", "reasoning_effort"):
        value = getattr(first, name)
        assert value is None or not isinstance(value, bool), f"{name} is a bool"
    _run(engine.ainvoke(_io(1, "LLM_CALL")))
    assert engine.describe() == first, "a call changed what describe() says"


@invariant("EN-06", "reset_turn_state() takes it back to how it answered when new.")
def _reset(s: EngineSubject) -> None:
    engine = s.engine()
    io = _io(1, "LLM_CALL")
    first = _run(engine.ainvoke(io))
    _run(engine.ainvoke(_io(2, "TOOL_CALL")))
    engine.reset_turn_state()
    again = _run(engine.ainvoke(io))
    assert first.model_dump() == again.model_dump(), "it answered the same call differently after a reset"


@invariant("EN-07", "A cancelled call is cancelled, not turned into a return.")
def _cancel(s: EngineSubject) -> None:
    engine = s.engine()

    async def go() -> None:
        task = asyncio.ensure_future(engine.ainvoke(_io(1, "LLM_CALL")))
        await asyncio.sleep(0)  # let it start
        if task.done():
            return  # it answered without waiting: there was nothing to cancel
        task.cancel()
        try:
            got = await task
        except asyncio.CancelledError:
            return
        raise AssertionError(f"a cancelled call answered {got.response_kind} instead of being cancelled")

    _run(go())


def subject_for(cls: type, plugin_name: str, params: dict) -> EngineSubject:
    return EngineSubject(lambda: cls(**params), plugin_name)


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class EngineConformance(Conformance):
    """Pytest mixin: set ``make`` to a function that builds a fresh engine, and every invariant runs as a test."""

    kit = KIT

    make: Callable[..., Any] | None = None
    plugin_name: str = "engine"

    def _subject(self) -> EngineSubject:
        assert self.make is not None, "set make"
        return EngineSubject(self.make, self.plugin_name)
