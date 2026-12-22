#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Settings a run applies that the compiled Agent or MAS file does not carry, with the spec that owns each.

A kernel setting has one owner: the governance stanza of a Control (``max_gov_retries``), the RuntimeEngine infra
(``engine:``), the infra pipeline (retry layers). None of them is a field of an Agent or MAS, so ``compile`` cannot
write them into the file without inventing a field. It reports them instead, in the header, each under its owner,
with the value this agent resolves to: the owner's own setting if it has one, else the kernel default. A setting
with no value (a limit left unset) is not listed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

GOVERNANCE_OWNER = "Control (or spec.governance)"
ENGINE_OWNER = "RuntimeEngine infra (spec.engine)"
_GOVERNANCE_KEYS = ("max_gov_retries", "gov_policy_profile", "gov_ingress_profile")
# kernel field -> the key a RuntimeEngine infra file spells it with
_ENGINE_KEYS = {
    "engine_queue_depth": "queue_depth",
    "max_auto_steps": "max_auto_steps",
    "enforce_tool_timeouts": "enforce_tool_timeouts",
    "tool_worker": "tool_worker",
    "tool_concurrency": "tool_concurrency",
}


def _plain(value: Any) -> Any:
    return getattr(value, "name", value)


def governance_items(
    agent_spec: Mapping[str, Any],
    *,
    control_rows: Sequence[dict[str, Any]],
    agent_id: str,
    entry_id: str,
    groups: Mapping[str, Sequence[str]] | None,
) -> list[Any]:
    """The governance list the run uses: the matching Controls' union, else the agent's own (leftover) list."""
    from mas.ctl.session.flavour_control.plugins import control_lists_for_agent

    named = control_lists_for_agent(control_rows, agent_id=agent_id, entry_id=entry_id, groups=groups)
    return list(named.get("governance") or agent_spec.get("governance") or [])


def kernel_settings(governance: Sequence[Any], runtime_engine: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """``{owner: {setting: value}}`` for one agent. Defaults come from ``KernelConfig`` and from the default governance
    policy, the run's own sources."""
    from mas.library.standard.lib.governance.policy import PolicyParams
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.spec.gov import parse_gov_spec

    kernel = KernelConfig()
    policy = PolicyParams()
    binding = parse_gov_spec(list(governance))
    set_by_owner = {key: getattr(binding, key) for key in _GOVERNANCE_KEYS}
    out: dict[str, dict[str, Any]] = {
        GOVERNANCE_OWNER: {
            key: _plain(value if value is not None else getattr(policy if key.startswith("gov_") else kernel, key))
            for key, value in set_by_owner.items()
        }
    }
    raw = dict(runtime_engine or {})
    engine: dict[str, Any] = {}
    for field_name, key in _ENGINE_KEYS.items():
        value = raw[field_name] if field_name in raw else raw.get(key, getattr(kernel, field_name))
        if value is not None:
            engine[key] = value
    out[ENGINE_OWNER] = engine
    return {owner: values for owner, values in out.items() if values}


def render_settings(settings: Mapping[str, Mapping[str, dict[str, Any]]]) -> list[str]:
    """Header lines for ``{agent_id: kernel_settings(...)}``; agents with the same settings share one block."""
    groups: dict[str, list[str]] = {}
    blocks: dict[str, Mapping[str, dict[str, Any]]] = {}
    for agent_id, values in settings.items():
        key = repr(sorted((owner, sorted(v.items())) for owner, v in values.items()))
        groups.setdefault(key, []).append(agent_id)
        blocks[key] = values
    lines: list[str] = []
    for key, agent_ids in groups.items():
        title = "# Run-time settings not written in this file"
        if len(settings) > 1:
            title += f" ({', '.join(agent_ids)})"
        lines.append(f"{title}, by the spec that owns them:")
        for owner, values in blocks[key].items():
            lines.append(f"#   {owner}: " + ", ".join(f"{k}={v}" for k, v in values.items()))
    return lines
