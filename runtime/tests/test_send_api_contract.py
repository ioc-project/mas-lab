#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The send API seam: which send APIs a spec names, and how they are looked up."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mas.runtime.boundary.send_api import SendApiError, build_send_api, parse_send_api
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
