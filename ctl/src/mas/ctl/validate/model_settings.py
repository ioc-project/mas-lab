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


def _unknown_hint(name: str) -> str:
    return (
        f"model {name!r} is not in the model catalog, so its context window, pricing and settings are unknown "
        "(give context_window on the row, or let an infra declare it under models.served)"
    )


def unknown_model_findings(spec: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(path, message)`` for each named model of an agent's ``spec.models[]`` that the model catalog does not know.

    ``any``, ``scripted`` (a lab stand-in) and an omitted name are skipped.
    A name an infra serves under ``models.served`` is unknown here (the agent is read alone): a warning.
    """
    from mas.ctl.session.engine_factory import _requires_concrete_model
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    if not _requires_concrete_model({"spec": spec}):
        return []  # a pattern that never calls an LLM (scripted) names a pseudo-model
    catalog = default_model_catalog()
    rows = spec.get("models")
    out: list[tuple[str, str]] = []
    for index, row in enumerate(rows if isinstance(rows, list) else ()):
        name = str(row.get("model") or "").strip() if isinstance(row, dict) else ""
        if name and name not in ("any", "scripted") and catalog.get(name) is None:
            label = str(row.get("id") or index)
            out.append((f"spec.models[{label}].model", _unknown_hint(name)))
    return out


def served_model_findings(models: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(path, message)`` for the ``models`` block of an LLMProxy infra.

    A ``served`` row whose real model the catalog does not know; a ``mappings`` line (an alias for a provider
    id) that no row covers and whose names the catalog does not know either, so the real model behind it
    is undeclared.
    """
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    catalog = default_model_catalog()
    out: list[tuple[str, str]] = []
    declared: set[str] = set()
    for index, row in enumerate(models.get("served") or []):
        if not isinstance(row, dict):
            continue
        model = str(row.get("model") or "").strip()
        declared.update((model, str(row.get("alias") or model).strip()))
        if model and catalog.get(model) is None:
            out.append((f"spec.models.served[{index}].model", _unknown_hint(model)))
    mappings = models.get("mappings") or {}
    for src, dst in mappings.items() if isinstance(mappings, dict) else ():
        end, seen = str(dst or ""), set()
        while end in mappings and end not in seen:  # a chain ends at the provider id
            seen.add(end)
            end = str(mappings[end] or "")
        names = {str(src), str(dst or ""), end}
        if declared & names or any(catalog.get(n) is not None for n in names if n):
            continue
        out.append(
            (
                f"spec.models.mappings.{src}",
                f"the real model behind {str(src)!r} is not declared and the model catalog does not know it: add a "
                f"models.served row ({{model: <real model>, alias: {end or src}}})",
            )
        )
    return out
