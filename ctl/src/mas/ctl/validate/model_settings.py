#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the model catalog says about the values of a ``spec.models[]`` row: the checks a schema cannot make.

``mas-ctl validate`` and the engine's startup report a finding as a warning; a live change that would introduce one
is refused (see ``mas.ctl.session.live_change``). One function, so the three never disagree.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _model_name(spec: Mapping[str, Any], row: dict[str, Any]) -> str:
    from mas.runtime.engine.llm_model_catalog import resolve_model_recursive

    name = str(row.get("model") or "")
    return resolve_model_recursive(name, None) or name


def _check_effort(spec: Mapping[str, Any], row: dict[str, Any], value: Any) -> list[str]:
    from mas.runtime.engine.llm_model_catalog import default_model_catalog
    from mas.runtime.engine.llm_reasoning import REASONING_EFFORTS

    if not isinstance(value, str) or value not in REASONING_EFFORTS:
        return [f"reasoning.effort {value!r} is not one of {', '.join(REASONING_EFFORTS)}"]
    if value in {"none", "disable"}:
        return []
    name = _model_name(spec, row)
    info = default_model_catalog().get(name)
    if info is None:
        return []  # a model the catalog does not know is not gated
    if not info.supports("reasoning.effort"):
        return [f"model {name!r} does not support reasoning.effort"]
    setting = info.setting("reasoning.effort")
    if setting is not None and setting.enum and value not in setting.enum:
        return [f"model {name!r} takes reasoning.effort {', '.join(map(str, setting.enum))}, not {value!r}"]
    return []


def _check_budget(spec: Mapping[str, Any], row: dict[str, Any], value: Any) -> list[str]:
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return [f"reasoning.budget_tokens {value!r} must be a whole number of tokens, at least 1"]
    name = _model_name(spec, row)
    info = default_model_catalog().get(name)
    if info is None:
        return []
    if not info.supports("reasoning.budget_tokens"):
        return [f"model {name!r} does not support reasoning.budget_tokens"]
    if info.max_thinking_tokens is not None and value > info.max_thinking_tokens:
        return [f"model {name!r} thinks at most {info.max_thinking_tokens} tokens, not {value}"]
    return []


def _check_temperature(spec: Mapping[str, Any], row: dict[str, Any], value: Any) -> list[str]:
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    if isinstance(value, bool) or not isinstance(value, int | float):
        return [f"temperature {value!r} must be a number"]
    name = _model_name(spec, row)
    info = default_model_catalog().get(name)
    if info is None:
        return []
    if not info.supports("temperature"):
        return [f"model {name!r} does not support temperature"]
    setting = info.setting("temperature")
    if setting is not None:
        if setting.minimum is not None and value < setting.minimum:
            return [f"model {name!r} takes temperature from {setting.minimum}, not {value}"]
        if setting.maximum is not None and value > setting.maximum:
            return [f"model {name!r} takes temperature up to {setting.maximum}, not {value}"]
    return []


_CHECKS = {
    "effort": _check_effort,
    "budget_tokens": _check_budget,
}


def model_setting_findings(spec: Mapping[str, Any]) -> list[str]:
    """What the catalog refuses in the values of the model rows of *spec*, as ``path: message``."""
    findings: list[str] = []
    rows = spec.get("models")
    for index, row in enumerate(rows if isinstance(rows, list) else ()):
        if not isinstance(row, dict):
            continue
        label = str(row.get("id") or row.get("model") or index)
        reasoning = row.get("reasoning") if isinstance(row.get("reasoning"), dict) else {}
        for key, check in _CHECKS.items():
            if key in reasoning:
                findings.extend(f"models[{label}].reasoning.{key}: {msg}" for msg in check(spec, row, reasoning[key]))
        if "temperature" in row:
            findings.extend(
                f"models[{label}].temperature: {msg}" for msg in _check_temperature(spec, row, row["temperature"])
            )
    return findings
