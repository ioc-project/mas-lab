#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Fill the kernel ``roster`` map of every agent a session has just built."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.ctl.compose.models import EffectiveBindManifest
from mas.runtime.driver.instance import RuntimeInstance


def fill_session_roster(bind: EffectiveBindManifest, instances: Mapping[str, Any]) -> None:
    """Give each runtime instance the roster of the whole session: agent id, the workflow role, the model it runs."""
    from mas.runtime.engine.leaf import leaf_engine
    from mas.runtime.state.kernel_maps import fill_roster

    config = bind.composed_application.config if bind.composed_application is not None else None
    spec = (config.get("spec") if isinstance(config, dict) else None) or {}
    workflow = spec.get("workflow") if isinstance(spec.get("workflow"), dict) else {}
    roles = {}
    for node in workflow.get("nodes") or []:
        if isinstance(node, dict) and node.get("role"):
            for key in (node.get("id"), node.get("agent")):
                if key:
                    roles[str(key)] = str(node["role"])
    rows = {
        agent_id: (
            roles.get(agent_id, ""),
            str(getattr(leaf_engine(getattr(instance.driver, "engine", None)), "model", "") or ""),
        )
        for agent_id, instance in instances.items()
        if isinstance(instance, RuntimeInstance)
    }
    for instance in instances.values():
        if isinstance(instance, RuntimeInstance):
            fill_roster(instance.kernel.config.state, rows)
