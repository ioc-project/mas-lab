#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl validate`` runs the same check on a model row's reasoning that the session runs on a change."""

from __future__ import annotations

import logging

from mas.ctl.validate import validate_data
from mas.library.standard.lib.llm.reasoning import reasoning_settings_from_entry
from mas.runtime.deprecation import reset_deprecation_warnings


def _agent(reasoning: dict | None = None, **row: object) -> dict:
    model = {"id": "main", "model": "gpt-5", **row, **({"reasoning": reasoning} if reasoning else {})}
    return {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "a"},
        "spec": {"description": "d", "models": [model]},
    }


def _warnings(data: dict) -> list[str]:
    result = validate_data(data, kind="agent", resolve_refs=False)
    return [i.message for i in result.issues if i.level == "warning"]


def test_an_effort_the_model_refuses_is_a_warning_naming_its_path() -> None:
    [msg] = [m for m in _warnings(_agent({"effort": "high"}, model="gpt-4o")) if "effort" in m]
    assert "models[main].reasoning.effort" in msg and "does not support" in msg


def test_an_effort_outside_the_schema_list_is_refused() -> None:
    assert not validate_data(_agent({"effort": "hgih"}), kind="agent", resolve_refs=False).ok


def test_a_good_effort_is_quiet() -> None:
    assert not [m for m in _warnings(_agent({"effort": "high"})) if "reasoning" in m]


def test_the_old_spelling_warns_in_validate_and_at_load(caplog) -> None:
    messages = _warnings(_agent(reasoning_effort="low"))
    assert any("reasoning_effort" in m and "0.3" in m for m in messages)
    reset_deprecation_warnings()
    with caplog.at_level(logging.WARNING, logger="mas.runtime"):
        settings = reasoning_settings_from_entry({"model": "gpt-5", "reasoning_effort": "low"}, model="gpt-5")
    assert settings.effort == "low"
    assert "reasoning_effort" in caplog.text and "Use reasoning.effort" in caplog.text
