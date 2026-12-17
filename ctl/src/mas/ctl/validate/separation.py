#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model/access separation rules: what the schemas cannot say.

The forbidden spec keys of Agent, MAS and Overlay (infra refs, runtime refs, execution, identity) are the schemas'
``additionalProperties``; here, a Flavour's forbidden blocks and the access and model keys anywhere in a MAS or
Overlay."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

# Keep in sync with mas.ctl.overlay.canvas.CANVAS_EXTENSION_KEYS.
_CANVAS_EXTENSION_KEYS = ("x-canvas-positions", "x-canvas-node-ids", "x-text-input")


def _is_set(val: Any) -> bool:
    return val is not None and val != "" and val is not False


def _iter_paths(obj: Any, prefix: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else k
            yield from _iter_paths(v, p)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            yield from _iter_paths(item, f"{prefix}[{i}]")
    else:
        yield prefix, obj


class SeparationValidator(ABC):
    kind: ClassVar[str]

    @classmethod
    def collect_violations(cls, data: dict[str, Any]) -> list[str]:
        return cls._collect_violations(data)

    @classmethod
    @abstractmethod
    def _collect_violations(cls, data: dict[str, Any]) -> list[str]: ...


class FlavourSeparationValidator(SeparationValidator):
    kind = "flavour"

    # A flavour links the logic spec to the infra; these belong to kind: Agent
    # (llm, skills). Offline LLM is llm_cache replay, not a Flavour field.
    # See docs/design/flavour-boundary.md.
    _FORBIDDEN_BLOCKS: ClassVar[dict[str, str]] = {
        "llm": "spec.llm belongs in kind: Agent (spec.models), not Flavour",
        "skills": "spec.skills belongs in kind: Agent, not Flavour",
        "prefer_local": "spec.prefer_local belongs in workspace infra_refs / runtime tuning, not Flavour",
    }

    @classmethod
    def _collect_violations(cls, data: dict[str, Any]) -> list[str]:
        spec = data.get("spec", {}) or {}
        violations: list[str] = []
        for key, message in cls._FORBIDDEN_BLOCKS.items():
            if spec.get(key):
                violations.append(message)
        if spec.get("infra_refs"):
            violations.append("spec.infra_refs is forbidden in Flavour — use workspace or --infra-ref")
        if _is_set(spec.get("infra_ref")):
            violations.append("spec.infra_ref is forbidden in Flavour — use workspace or --infra-ref")
        return violations


class MASSeparationValidator(SeparationValidator):
    kind = "mas"
    _ACCESS_KEYS: ClassVar[frozenset[str]] = frozenset({"api_base", "api_key"})

    @classmethod
    def _collect_violations(cls, data: dict[str, Any]) -> list[str]:
        violations: list[str] = []
        for path, val in _iter_paths(data):
            if path.startswith("spec.agency.agents["):
                continue
            key = path.rsplit(".", 1)[-1].split("[")[0]
            if key in cls._ACCESS_KEYS and _is_set(val):
                violations.append(f"{path} is an access concern — move to flavour/infra bundle")
            if key == "model" and _is_set(val):
                violations.append(f"{path} is model-selection — move to agent spec.models")
        return violations


class OverlaySeparationValidator(MASSeparationValidator):
    kind = "overlay"

    @classmethod
    def _collect_violations(cls, data: dict[str, Any]) -> list[str]:
        violations: list[str] = []
        spec = data.get("spec") or {}
        target_kind = str((spec.get("target") or {}).get("kind") or "").strip().lower()
        for path, val in _iter_paths(data):
            if "agency.agents[" in path:
                continue
            if any(path == key or path.startswith(f"{key}.") for key in _CANVAS_EXTENSION_KEYS):
                continue
            key = path.rsplit(".", 1)[-1].split("[")[0]
            if key in cls._ACCESS_KEYS and _is_set(val):
                violations.append(f"{path} is an access concern — move to flavour/infra bundle")
            if key == "model" and _is_set(val):
                if target_kind == "agent" and path.startswith("spec.patch"):
                    continue
                violations.append(f"{path} is model-selection — move to agent spec.models")
        return violations


class PlacementPlanSeparationValidator(SeparationValidator):
    kind = "placement_plan"

    @classmethod
    def _collect_violations(cls, data: dict[str, Any]) -> list[str]:
        violations: list[str] = []
        spec = data.get("spec") or {}
        for agent in spec.get("agents") or []:
            if not isinstance(agent, dict):
                continue
            aid = agent.get("id", "?")
            if "runtime" in agent and isinstance(agent["runtime"], dict):
                if "pattern_plugin_id" in agent["runtime"]:
                    violations.append(
                        f"spec.agents[{aid!r}].runtime.pattern_plugin_id belongs in EffectiveBind, not PlacementPlan"
                    )
            if "engine" in agent:
                violations.append(
                    f"spec.agents[{aid!r}].engine belongs in EffectiveBind (infra bind), not PlacementPlan"
                )
        return violations


_SEPARATION: dict[str, type[SeparationValidator]] = {
    "flavour": FlavourSeparationValidator,
    "mas": MASSeparationValidator,
    "overlay": OverlaySeparationValidator,
    "patch": OverlaySeparationValidator,
    "placement_plan": PlacementPlanSeparationValidator,
}


def check_separation(data: dict[str, Any], kind: str | None) -> list[str]:
    if not kind:
        return []
    validator = _SEPARATION.get(kind.lower())
    if validator is None:
        return []
    return validator.collect_violations(data)
