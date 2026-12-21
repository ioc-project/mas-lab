#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Every field of the kernel state declares its scope, and a new turn clears the turn-scoped ones."""

from __future__ import annotations

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import STORE_FIELDS, STORE_SCOPES, QProduct, scopes
from mas.runtime.registry import get_registry
from mas.runtime.schema.ingress import UserInputReceived

SCOPES = {"turn", "session", "flow", "pattern"}


def _initial(name: str):
    """The value a field has in a fresh state (read through the name a design pattern knows it by)."""
    return getattr(QProduct(), name)


def _dirty(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 7
    if isinstance(value, str):
        return value + "x"
    return value


def test_every_state_field_declares_a_scope() -> None:
    # Kills: adding a field to QProduct without saying whether a new turn clears it.
    declared = scopes()
    assert {name: scope for name, scope in declared.items() if scope not in SCOPES} == {}
    from dataclasses import fields

    plain = {f.name for f in fields(QProduct) if f.metadata.get("scope") != "store"}
    stores = {f.name for f in fields(QProduct) if f.metadata.get("scope") == "store"}
    assert set(declared) == plain | set(STORE_FIELDS)
    assert {store for store, _at in STORE_FIELDS.values()} == stores  # a store field no table names has no scope
    assert set(STORE_SCOPES) == set(STORE_FIELDS)


def _patterns() -> dict[str, type]:
    """Every registered design pattern class, once (aliases resolve to the same class)."""
    registry = get_registry()
    found: dict[str, type] = {}
    for name in registry.list_names("design_pattern"):
        variant = registry.resolve_by_type("design_pattern", name)
        if variant is not None:
            cls = variant.load_class()
            found.setdefault(f"{cls.__module__}.{cls.__qualname__}", cls)
    return found


def _put(q: QProduct, name: str, value: object) -> None:
    if name in STORE_FIELDS:
        q.assign(name, value)
    else:
        setattr(q, name, value)


@pytest.mark.parametrize("pattern_cls", list(_patterns().values()), ids=list(_patterns()))
def test_a_user_input_from_idle_clears_every_turn_scoped_field(pattern_cls: type) -> None:
    # Kills: a turn-scoped field cleared only inside one pattern's transition (the leak that kept an
    # approval or a retry count across turns), or a turn-scoped field no pattern clears.
    turn = [name for name, scope in scopes().items() if scope == "turn"]
    assert turn
    kernel = RuntimeKernel(config=KernelConfig(), plugin=pattern_cls())
    for name in turn:
        _put(kernel.q, name, _dirty(_initial(name)))
        assert getattr(kernel.q, name) != _initial(name)
    kernel.transition(UserInputReceived(user_turn_id="u1", text="hi"))
    leaked = {name: getattr(kernel.q, name) for name in turn if getattr(kernel.q, name) != _initial(name)}
    assert leaked == {}
