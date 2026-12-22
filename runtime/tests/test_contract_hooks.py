#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A hook the runtime looks up by name is a hook its contract declares."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from mas.runtime.contracts.governance import (
    AdmissionPolicy,
    GovernancePlugin,
    HitlResolveVerifier,
    IngressGovernancePlugin,
)
from mas.runtime.contracts.hooks import HOOKS, hook
from mas.runtime.machines.journal import JournalStore

SRC = Path(__file__).resolve().parents[1] / "src" / "mas" / "runtime"
# ``decide`` and ``append`` are common method names (a design pattern has its own ``decide``).
ALL_DECLARED = frozenset().union(*HOOKS.values()) - {"decide", "append"}


def _members(protocol: type) -> set[str]:
    return {name for name in vars(protocol) if callable(vars(protocol)[name]) and not name.startswith("_")}


@pytest.mark.parametrize(
    ("contract", "protocols"),
    [
        ("governance", [GovernancePlugin, AdmissionPolicy, HitlResolveVerifier]),
        ("ingress_governance", [IngressGovernancePlugin]),
        ("journal", [JournalStore]),
    ],
)
def test_every_method_of_a_protocol_is_a_declared_hook(contract: str, protocols: list[type]) -> None:
    declared = {name for protocol in protocols for name in _members(protocol)}
    assert declared <= HOOKS[contract]


def test_an_undeclared_hook_is_refused() -> None:
    with pytest.raises(KeyError, match="not a hook of the governance contract"):
        hook(object(), "governance", "evaluate_nothing")


def test_a_missing_hook_is_none_and_a_present_one_is_returned() -> None:
    class Plugin:
        def on_transition(self, transition: object) -> None: ...

    assert hook(Plugin(), "governance", "on_transition") is not None
    assert hook(Plugin(), "governance", "evaluate_hitl_resolve") is None


def _calls(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node


def test_every_hook_the_runtime_dispatches_is_declared() -> None:
    """``hook(plugin, contract, name)`` with literals names a declared hook, and a hook name is not
    looked up with a bare ``getattr`` next to the declaration."""
    undeclared: list[str] = []
    bare: list[str] = []
    for path in SRC.rglob("*.py"):
        if path.name == "hooks.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in _calls(tree):
            func = call.func
            if isinstance(func, ast.Name) and func.id in {"hook", "plugin_hook"} and len(call.args) == 3:
                contract, name = call.args[1], call.args[2]
                if isinstance(contract, ast.Constant) and isinstance(name, ast.Constant):
                    if name.value not in HOOKS.get(contract.value, frozenset()):
                        undeclared.append(f"{path.relative_to(SRC)}:{call.lineno} {contract.value}.{name.value}")
            elif isinstance(func, ast.Name) and func.id == "getattr" and len(call.args) >= 2:
                name = call.args[1]
                if isinstance(name, ast.Constant) and name.value in ALL_DECLARED:
                    bare.append(f"{path.relative_to(SRC)}:{call.lineno} getattr(..., {name.value!r})")
    assert not undeclared, f"dispatched but not declared: {undeclared}"
    assert not bare, f"declared hooks must be reached through hook(): {bare}"
