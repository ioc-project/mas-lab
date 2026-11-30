#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Stateful governance plugins get a map each, however many of the same plugin a chain holds."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from mas.runtime.boundary.gov.plugin import GovernancePluginChain
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.state import PluginState, Stateful, state_field


@dataclass
class _Seen(PluginState):
    n: int = state_field(0)


class _Counting(Stateful):
    plugin_id = "counting@v1"

    def __init__(self) -> None:
        self.state = _Seen()

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        self.state.n += 1
        return GovDecision.ALLOW, "counting", "ok"


def test_a_second_instance_of_the_same_plugin_gets_its_own_numbered_map() -> None:
    """Kills: a config that raises 'map already declared' for two instances of one plugin (the old code accepted it)."""
    first, second, third = _Counting(), _Counting(), _Counting()
    config = KernelConfig(egress_governance_plugin=GovernancePluginChain([first, second, third]), agent_id="desk")
    registry = config.state
    assert registry.owned("desk/counting@v1") is first.state
    assert registry.owned("desk/counting@v1/2") is second.state
    assert registry.owned("desk/counting@v1/3") is third.state


def test_the_maps_of_two_instances_restore_to_the_instance_that_wrote_them() -> None:
    first, second = _Counting(), _Counting()
    config = KernelConfig(egress_governance_plugin=GovernancePluginChain([first, second]), agent_id="desk")
    first.state.n, second.state.n = 3, 9
    saved = config.state.snapshot()
    new_first, new_second = _Counting(), _Counting()
    loaded = KernelConfig(egress_governance_plugin=GovernancePluginChain([new_first, new_second]), agent_id="desk")
    loaded.state.restore(saved, in_process=False)
    assert (new_first.state.n, new_second.state.n) == (3, 9)


def test_a_copy_of_the_config_binds_the_same_plugin_again_under_the_same_name() -> None:
    """Kills: a plugin that finds its own map taken and moves to a numbered name when the config is copied."""
    plugin = _Counting()
    config = KernelConfig(egress_governance_plugin=plugin, agent_id="desk")
    copy = replace(config, hitl_on_tool=True)
    assert copy.state.owned("desk/counting@v1") is plugin.state
    assert not copy.state.has("desk/counting@v1/2")
