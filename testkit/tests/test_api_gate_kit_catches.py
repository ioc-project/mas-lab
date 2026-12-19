#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The API gate is mutation-tested: each broken gate turns the shared probe, and the three kits that use it, red.

A plugin never touches a machine: it calls an API the host built from what the plugin declared. The probe
(``probe_undeclared``) asks, for every API of a kind the plugin did not declare, for a typed refusal, one
``api_refused`` event and an unmoved machine. The mutants below are gates that do not do that."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import pytest
from mas.library.standard.plugins.engine_tools.subagent_spawner import SubagentSpawner
from mas.library.standard.plugins.system_tools.timer import TimerPlugin
from mas.runtime.boundary import apis
from mas.testkit.contracts import engine_tool_provider as et
from mas.testkit.contracts import identity_scheme as ident
from mas.testkit.contracts import timer as tm
from mas.testkit.contracts.base import probe_undeclared

REAL_BUILD = apis.build_api


class Machine:
    """What a stub door moves, so a refusal that reaches the machine is seen."""

    def __init__(self) -> None:
        self.inputs: list[str] = []

    def door(self, name: str) -> Callable[..., Any]:
        def go(*_a: Any, **_k: Any) -> str:
            self.inputs.append(name)
            return name

        return go


def _doors(m: Machine, kind: str) -> dict[str, Callable[..., Any]]:
    return {full: m.door(full) for full, spec in apis.ALL.items() if kind in spec.kinds}


def _probe(declared: Any, m: Machine | None = None, kind: str = "engine_tool_provider") -> list[str]:
    m = m or Machine()
    return probe_undeclared(kind, "p", apis.expand(declared), _doors(m, kind), probe=lambda: tuple(m.inputs))


# ---- the gate holds -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("declared", [(), ("children",), ("children.spawn",), ("children.run", "children.stop")])
def test_a_gate_that_holds_passes_the_probe(declared: tuple[str, ...]) -> None:
    assert _probe(declared) == []


def test_every_kind_of_the_vocabulary_passes_with_nothing_declared() -> None:
    kinds = {k for spec in apis.ALL.values() for k in spec.kinds}
    for kind in sorted(kinds):
        assert _probe((), kind=kind) == [], kind


# ---- the mutants --------------------------------------------------------------------------------------------------


def _mutant(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    def build(kind, plugin, declared, doors, **kw):  # noqa: ANN001, ANN202
        if how == "silent":
            kw["emit"] = lambda _event: None
        api = REAL_BUILD(kind, plugin, declared, doors, **kw)
        for group, ns in api.groups.items():
            for name in vars(ns):
                full = f"{group}.{name}"
                if full in api.declared or full not in doors:
                    continue
                if how == "no_gate":  # the door is open to a plugin that never declared it
                    setattr(ns, name, doors[full])
                elif how == "acts_then_refuses":  # the machine gets the input, and then the call is refused
                    real = getattr(ns, name)

                    def go(*a, _real=real, _door=doors[full], **k):  # noqa: ANN002, ANN003, ANN202
                        _door(*a, **k)
                        return _real(*a, **k)

                    setattr(ns, name, go)
                elif how == "wrong_name":

                    def wrong(*_a, _full=full, **_k):  # noqa: ANN002, ANN003, ANN202
                        raise apis.ApiNotDeclared(kind, plugin, _full + "_x")

                    setattr(ns, name, wrong)
                elif how == "leaks_a_value":
                    real = getattr(ns, name)

                    def leak(*a, _full=full, _emit=kw.get("emit"), **_k):  # noqa: ANN002, ANN003, ANN202, B008
                        if _emit:
                            _emit({"event": "api_refused", "kind": kind, "plugin": plugin, "api": _full, "args": a})
                        raise apis.ApiNotDeclared(kind, plugin, _full)

                    setattr(ns, name, leak)
        return api

    monkeypatch.setattr(apis, "build_api", build)


@pytest.mark.parametrize(
    ("how", "needle"),
    [
        ("no_gate", "was not refused"),
        ("acts_then_refuses", "moved the state"),
        ("silent", "not one api_refused"),
        ("wrong_name", "was refused as"),
    ],
)
def test_a_broken_gate_turns_the_probe_red(monkeypatch: pytest.MonkeyPatch, how: str, needle: str) -> None:
    _mutant(monkeypatch, how)
    found = _probe(("children.spawn",))
    assert any(needle in line for line in found), found


def test_an_event_that_carries_values_turns_the_probe_red(monkeypatch: pytest.MonkeyPatch) -> None:
    def build(kind, plugin, declared, doors, **kw):  # noqa: ANN001, ANN202
        emit = kw["emit"]
        kw["emit"] = lambda event: emit({**event, "args": ["secret"]})
        return REAL_BUILD(kind, plugin, declared, doors, **kw)

    monkeypatch.setattr(apis, "build_api", build)
    assert any("names only" in line for line in _probe(()))


# ---- the three kits that use the probe ----------------------------------------------------------------------------


def _spawner_rows() -> list[tuple[str, str, str, str]]:
    return et.run_invariants(et.subject_for(SubagentSpawner, "spawn_subagent", {}), ["ET-14"])


def _timer_rows() -> list[tuple[str, str, str, str]]:
    return tm.run_invariants(tm.TimerSubject(TimerPlugin, "timer"), ["TM-16"])


def _identity_rows() -> list[tuple[str, str, str, str]]:
    from mas.library.standard.lib.identity.registry import lookup_scheme

    return ident.run_invariants(ident.subject_for(lookup_scheme("signed_badge"), "signed_badge", {}), ["IS-58"])


@pytest.mark.parametrize("rows", [_spawner_rows, _timer_rows, _identity_rows])
def test_the_real_plugins_pass_their_kit(rows: Callable[[], list]) -> None:
    got = rows()
    assert [verdict for _i, _s, verdict, _d in got] == ["ok"], got


@pytest.mark.parametrize("how", ["no_gate", "acts_then_refuses", "silent"])
def test_a_broken_gate_turns_the_engine_tool_and_timer_kits_red(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    _mutant(monkeypatch, how)
    assert _spawner_rows()[0][2] == "fail"
    assert _timer_rows()[0][2] == "fail"


@pytest.mark.parametrize("how", ["no_gate", "silent"])
def test_a_broken_gate_turns_the_identity_kit_red(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    from mas.library.standard.lib.identity import caller

    def build(*a: Any, **kw: Any) -> Any:
        if how == "silent":
            kw["emit"] = lambda _event: None
            return REAL_BUILD(*a, **kw)
        api = REAL_BUILD(*a, **kw)
        for op in apis.IDENTITY_CAPS:  # the wallet's own method answers for an operation it never declared
            setattr(api.identity, op, a[3][f"identity.{op}"])
        return api

    monkeypatch.setattr(caller, "build_api", build)
    assert _identity_rows()[0][2] == "fail"


# ---- debug mode ----------------------------------------------------------------------------------------------------


def test_debug_is_off_by_default_and_a_declared_call_is_the_host_function_itself() -> None:
    assert apis.debug() is False
    m = Machine()
    door = m.door("children.spawn")
    api = apis.build_api("engine_tool_provider", "p", {"children.spawn"}, {"children.spawn": door})
    assert api.children.spawn is door


def test_debug_adds_a_check_per_call_and_a_state_check_on_refusal() -> None:
    m = Machine()
    door = m.door("children.spawn")
    api = apis.build_api(
        "engine_tool_provider", "p", {"children.spawn"}, {"children.spawn": door}, debug_on=True, emit=lambda e: None
    )
    assert api.children.spawn is not door  # wrapped: it asserts the declaration on each call
    assert api.children.spawn() == "children.spawn"
    api.declared = frozenset()
    with pytest.raises(AssertionError, match="not declared"):
        api.children.spawn()


def test_debug_catches_a_refusal_that_moves_the_state() -> None:
    state = [0]

    def emit(_event: dict[str, Any]) -> None:
        state[0] += 1  # a refusal whose side effect reaches what the probe watches

    api = apis.build_api("engine_tool_provider", "p", (), {}, debug_on=True, emit=emit, probe=lambda: state[0])
    with pytest.raises(AssertionError, match="moved the state"):
        api.children.spawn()


def test_the_runtime_engine_spec_turns_debug_on() -> None:
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.spec.runtime_engine import apply_runtime_engine_to_kernel, normalize_runtime_engine_spec

    old = apis.set_debug(None)
    try:
        apply_runtime_engine_to_kernel(KernelConfig(), normalize_runtime_engine_spec({"engine": {"api_debug": True}}))
        assert apis.debug() is True
    finally:
        apis.set_debug(old)


def test_the_old_environment_switch_still_works_for_one_release_with_a_warning() -> None:
    from mas.runtime import hostenv

    old = apis.set_debug(None)
    try:
        with hostenv.overlay({"MAS_API_DEBUG": "1"}), pytest.warns(DeprecationWarning, match="engine.api_debug"):
            assert apis.debug() is True
        with hostenv.overlay({"MAS_API_DEBUG": "no"}):
            assert apis.debug() is False
    finally:
        apis.set_debug(old)


# ---- declaring -----------------------------------------------------------------------------------------------------


def test_a_name_outside_the_vocabulary_is_an_error_not_an_undeclared_api() -> None:
    class Typo:
        USES = frozenset({"childern"})

    with pytest.raises(ValueError, match="unknown API"):
        apis.declared_uses(Typo, "engine_tool_provider")


def test_a_kind_may_declare_only_the_apis_of_its_groups() -> None:
    class Greedy:
        USES = frozenset({"children"})

    with pytest.raises(ValueError, match="may not declare"):
        apis.declared_uses(Greedy, "summarizer")


def test_a_group_opens_into_its_apis_and_a_single_api_stays_single() -> None:
    assert apis.expand(["timers"]) == {"timers.arm", "timers.cancel", "timers.list"}
    assert apis.expand(["timers.arm"]) == {"timers.arm"}


def test_a_flag_still_counts_for_one_release_and_says_so_once(caplog: pytest.LogCaptureFixture) -> None:
    class Old:
        STARTS_CHILDREN = True

    with caplog.at_level(logging.WARNING, logger=apis.__name__):
        assert apis.declared_uses(Old, "engine_tool_provider") == apis.expand(["children"])
        apis.declared_uses(Old, "engine_tool_provider")
    assert [r.getMessage() for r in caplog.records].count(caplog.records[0].getMessage()) == 1
    assert "USES" in caplog.records[0].getMessage()


def test_a_flag_and_a_uses_that_disagree_are_an_error() -> None:
    class Both:
        STARTS_CHILDREN = True
        USES = frozenset({"children.spawn"})

    with pytest.raises(ValueError, match="flags it sets"):
        apis.declared_uses(Both, "engine_tool_provider")


# ---- the real doors ------------------------------------------------------------------------------------------------


def test_a_plugin_that_declared_no_children_api_cannot_start_a_child_through_its_context() -> None:
    from mas.runtime.boundary.engine_tools import gated_engine_tool_context

    class Quiet:
        USES = frozenset()

    facade = et._facade()
    context = gated_engine_tool_context(Quiet, facade)
    with pytest.raises(apis.ApiNotDeclared) as refused:
        context.spawn_instance({}, template_id="t")
    assert (refused.value.kind, refused.value.api) == ("engine_tool_provider", "children.spawn")
    assert facade.ledger.spawn_count("s") == 0
    assert facade.materialized.instances == {}


def test_a_wallet_that_declared_only_verify_cannot_sign_and_is_refused_as_unsatisfiable() -> None:
    import asyncio

    from mas.library.standard.lib.identity.caller import Caller, IdentityApiNotDeclared
    from mas.library.standard.lib.identity.registry import lookup_scheme

    caller = Caller("kit", lookup_scheme("none").from_spec({}))
    assert "identity.sign" not in caller.api.declared
    with pytest.raises(IdentityApiNotDeclared) as refused:
        asyncio.run(caller.sign({}))
    assert (refused.value.code, refused.value.reason) == ("unsatisfiable", "no_sign")
    assert caller.api.refused == 1
