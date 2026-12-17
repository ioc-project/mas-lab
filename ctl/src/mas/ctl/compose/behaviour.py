#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a resolved infra does besides routing: the part of it that can change a run's result.

Routing (the endpoint, the key, the ``mappings`` from a name to a provider id) never changes which answer a model
gives. Generation limits, a runtime engine and pipeline steps do, so a lab that wants to be reproducible declares
them itself. A cache and a scheduler change no result and are not behaviour.
"""

from __future__ import annotations

import json
from typing import Any

from mas.ctl.compose.models import ResolvedInfra

NEUTRAL_LAYERS = frozenset({"llm_cache", "llm_scheduler", "tool_cache"})


def _layers(pipeline: Any) -> list[str]:
    names = [
        str(step.get("layer") or step.get("middleware") or "") for step in pipeline or [] if isinstance(step, dict)
    ]
    return [n for n in names if n and n not in NEUTRAL_LAYERS]


def infra_behaviour(resolved: ResolvedInfra) -> dict[str, Any]:
    """The behaviour a resolved infra sets: ``{"generation": json, "runtime": json, "layers": [names]}``."""
    leaves = [resolved.llm_proxy, *resolved.llm_proxies.values()]
    generation = [leaf.get("generation") for leaf in leaves if isinstance(leaf, dict) and leaf.get("generation")]
    layers = [n for leaf in leaves if isinstance(leaf, dict) for n in _layers(leaf.get("pipeline"))]
    layers += _layers(resolved.tool_pipeline)
    out: dict[str, Any] = {}
    if generation:
        out["generation"] = json.dumps(generation, sort_keys=True, default=str)
    if resolved.runtime_engine:
        out["runtime"] = json.dumps(resolved.runtime_engine, sort_keys=True, default=str)
    if layers:
        out["layers"] = sorted(set(layers))
    return out


def undeclared(machine: dict[str, Any], lab: dict[str, Any]) -> list[str]:
    """What ``machine`` sets that ``lab`` does not set the same way, in words."""
    found = []
    if machine.get("generation") and machine["generation"] != lab.get("generation"):
        found.append("generation limits (`models.generation`)")
    if machine.get("runtime") and machine["runtime"] != lab.get("runtime"):
        found.append("runtime engine settings (`RuntimeEngine`)")
    for layer in machine.get("layers", []):
        if layer not in lab.get("layers", []):
            found.append(f"the `{layer}` step in the call pipeline")
    return found
