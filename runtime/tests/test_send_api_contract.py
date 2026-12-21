#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The send API seam: which send APIs a spec names, and how they are looked up."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mas.runtime.contracts.send_api import SendApiError, build_send_api, parse_send_api, roster_is_inline
from mas.runtime.registry import PluginUnavailable


def _spec(send_api: Any = None, **behavior: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {"communication": {"send_api": send_api} if send_api is not None else {}}
    if behavior:
        spec["behavior"] = behavior
    return spec


def test_absent_means_delegate_to_and_none_with_delegation_off() -> None:
    assert parse_send_api(None) == [("delegate_to", {})]
    assert parse_send_api(_spec()) == [("delegate_to", {})]
    assert parse_send_api(_spec(delegation_style="none")) == []
    assert parse_send_api(_spec([])) == []


def test_names_and_typed_rows_are_read_and_anything_else_is_refused() -> None:
    assert parse_send_api(_spec(["delegate_to", {"type": "send", "intents": ["task"]}])) == [
        ("delegate_to", {}),
        ("send", {"intents": ["task"]}),
    ]
    for bad in ("send", [3], [{"intents": []}], [" "]):
        with pytest.raises(SendApiError):
            parse_send_api(_spec(bad))


def test_the_installed_class_is_built_with_the_row_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[Any] = []

    class Fake:
        def __init__(self, params: Any) -> None:
            built.append(params)

    class Gone:
        def __init__(self, params: Any) -> None:
            raise PluginUnavailable("mas.send_api.gone", missing=["keyring"])

    classes = {"fake": Fake, "gone": Gone}
    registry = SimpleNamespace(
        resolve_by_type=lambda _type, kind: (
            SimpleNamespace(load_class=lambda: classes[kind]) if kind in classes else None
        )
    )
    monkeypatch.setattr("mas.runtime.registry.get_registry", lambda: registry)
    assert len(build_send_api(_spec([{"type": "fake", "x": 1}]))) == 1 and built == [{"x": 1}]
    with pytest.raises(SendApiError, match="not an installed"):
        build_send_api(_spec(["nope"]))
    with pytest.raises(SendApiError, match="not available"):
        build_send_api(_spec(["gone"]))


def _fake_registry(monkeypatch: pytest.MonkeyPatch, kinds: tuple[str, ...]) -> list[tuple[str, Any]]:
    built: list[tuple[str, Any]] = []

    def make(kind: str) -> type:
        class Api:
            def __init__(self, params: Any) -> None:
                built.append((kind, dict(params)))

        return Api

    registry = SimpleNamespace(
        resolve_by_type=lambda _type, kind: SimpleNamespace(load_class=lambda: make(kind)) if kind in kinds else None
    )
    monkeypatch.setattr("mas.runtime.registry.get_registry", lambda: registry)
    return built


def _peers(n: int, **communication: Any) -> dict[str, Any]:
    return {"communication": {"peers": [{"id": f"p{i}"} for i in range(n)], **communication}}


def test_a_small_roster_is_listed_and_a_large_one_is_looked_up(monkeypatch: pytest.MonkeyPatch) -> None:
    built = _fake_registry(monkeypatch, ("delegate_to", "send", "roster"))
    build_send_api(_peers(3))
    assert built == [("delegate_to", {})]
    built.clear()
    build_send_api(_peers(40))
    assert built == [("delegate_to", {"listed": False}), ("send", {"roster": "tool"}), ("roster", {})]
    built.clear()
    build_send_api(_peers(40, roster_inline_max=100))
    assert built == [("delegate_to", {})]
    assert roster_is_inline(None) is True and roster_is_inline(_peers(33)) is False


def test_a_send_with_roster_auto_resolves_to_inline_or_tool_and_adds_the_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = _fake_registry(monkeypatch, ("send", "roster"))
    build_send_api(_peers(2, send_api=["send"]))
    assert built == [("send", {"roster": "inline"})]
    built.clear()
    build_send_api(_peers(40, send_api=[{"type": "send", "peers": ["p1"]}]))
    assert built == [("send", {"peers": ["p1"], "roster": "tool"}), ("roster", {"peers": ["p1"]})]
    built.clear()
    build_send_api(_peers(40, send_api=["send", "roster"]))
    assert [kind for kind, _ in built] == ["send", "roster"]


def test_a_roster_lookup_that_is_not_installed_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_registry(monkeypatch, ("send",))
    with pytest.raises(SendApiError, match="'roster' is not an installed"):
        build_send_api(_peers(40, send_api=["send"]))
