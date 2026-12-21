#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kernel configuration — profile flags and per-run execution limits."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any

from mas.runtime.agent_defaults import default_pattern_plugin_id
from mas.runtime.schema.governance import GovIngressProfile, GovPolicyProfile
from mas.runtime.spec.defaults import DEFAULT_ENGINE_QUEUE_DEPTH, DEFAULT_MAX_AUTO_STEPS
from mas.runtime.state.registry import StateRegistry

if TYPE_CHECKING:
    from mas.runtime.boundary.gov.policy_engine import GovernancePolicyEngine
    from mas.runtime.kernel.bus import Bus


@dataclass(frozen=True)
class KernelConfig:
    pattern_plugin_id: str = field(default_factory=default_pattern_plugin_id)
    gov_policy_profile: GovPolicyProfile = GovPolicyProfile.BLOCK_DESTRUCTIVE
    gov_ingress_profile: GovIngressProfile = GovIngressProfile.PERMISSIVE
    gov_block_destructive: bool = False
    gov_trigger_destructive: bool = False
    max_gov_retries: int = 2
    hitl_on_tool: bool = False
    hitl_on_tool_result: bool = False
    hitl_once_per_turn: bool = False
    egress_governance_plugin: object | None = field(default=None, compare=False)
    # Call ceilings of the agent's own spec (``spec.budget``), outside the governance chain: they
    # keep applying with governance off and do not replace the default policy. See AdmissionPolicy.
    admission_plugins: tuple = field(default=(), compare=False)
    enable_memory_egress: bool = False
    enable_transport_egress: bool = False
    max_cot_pass: int = 1
    parallel_tool_calls: bool = True
    # Where sync plugin tools run on the async path (RuntimeEngine engine.tool_worker /
    # engine.tool_concurrency). Placement only: results and order are the same.
    tool_worker: str = "thread"
    tool_concurrency: int | None = None
    # Worker threads shared by sync plugins other than tools (engine.sync_threads). Placement only.
    # None leaves the process-wide pool as it is, so a child driver without the setting cannot shrink a parent's.
    sync_threads: int | None = None
    # Seconds one provider tool call may take (RuntimeEngine engine.timeout). None: no limit.
    engine_timeout_s: float | None = None
    # Off: only ``engine.timeout`` bounds a tool call. On (``engine.enforce_tool_timeouts``): the tool's own
    # ``timeout_seconds`` (manifest or ``get_timeout_seconds()``) bounds it too. Those were only advertised before.
    enforce_tool_timeouts: bool = False
    # engine.machine_events: observe the steps of the machines (``True``: all, or their names); off by default, it
    # only watches. A run is judged from its events, offline (``mas-ctl trace judge``).
    # The policy and workflow tables standing on the hooks of this kernel (set by ``with_policies``).
    policies: Any = field(default=None, compare=False, repr=False)
    machine_events: bool | tuple[str, ...] = False
    # engine.require_proofs: what a kernel does with a table nobody has checked (``machines/proof.py``): ``off``
    # (default) says nothing, ``warn`` logs it, ``refuse`` does not start. Each table's state is in machines_loaded.
    require_proofs: str = "off"
    engine_queue_depth: int = DEFAULT_ENGINE_QUEUE_DEPTH
    max_auto_steps: int | None = DEFAULT_MAX_AUTO_STEPS
    policy_engine: GovernancePolicyEngine | None = field(default=None, compare=False)
    ingress_governance_plugins: tuple = field(default=(), compare=False)
    enable_governance: bool = True
    enable_envelope_observability: bool = True
    # gdb and checkpoint helpers. They observe; they never BLOCK.
    # Off unless config.yaml plugins / spec.debug enable them.
    # The agent manifest's own spec: block (manifest["spec"]), for governance
    # plugins that need to reason about the agent's declared tools/context/
    # models rather than just the live transition stream. None when built
    # outside spec parsing (e.g. tests constructing KernelConfig directly).
    agent_spec: dict[str, Any] | None = field(default=None, compare=False)
    # This agent's id in a MAS (metadata.name / bind agent_id). Empty when the
    # kernel is built outside a MAS (standalone chat, tests).
    agent_id: str = ""
    # Optional sink: Session.on_governance_decision. compare=False so tests
    # constructing KernelConfig() still match. Called after authorize/validate.
    on_decision_snapshot: Any | None = field(default=None, compare=False, repr=False)
    # Executors that answer a command of the kernel's bus in place of the default one, by command type (a stub in a
    # test, another judge in a harness). Each is ``(command, config) -> answer``; the answer is checked as any other.
    executors: Any | None = field(default=None, compare=False, repr=False)
    # Named maps for this session. The kernel owns them; plugins read through view().
    state: StateRegistry = field(default_factory=StateRegistry, compare=False, repr=False)

    @cached_property
    def bus(self) -> Bus:
        """The inner edge of a kernel running under this configuration (see :mod:`mas.runtime.kernel.bus`)."""
        from mas.runtime.kernel.bus import Bus

        return Bus(self)

    def __post_init__(self) -> None:
        from mas.runtime.boundary.gov.ingress_chain import RegisteredIngressPlugin
        from mas.runtime.state.kernel_maps import ensure_kernel_maps
        from mas.runtime.state.permits import ensure_permits

        ensure_kernel_maps(self.state)
        ensure_permits(self.state)
        self._bind_governance(self.egress_governance_plugin)
        for entry in self.ingress_governance_plugins:
            if isinstance(entry, RegisteredIngressPlugin):
                self._bind_governance(entry.plugin)

    def _bind_governance(self, plugin: object | None) -> None:
        """Declare the map of each Stateful governance plugin; a second instance of a plugin gets a numbered name."""
        from mas.runtime.boundary.gov.plugin import GovernancePluginChain
        from mas.runtime.state.fields import Stateful
        from mas.runtime.state.registry import plugin_map_name

        if isinstance(plugin, GovernancePluginChain):
            for child in plugin.plugins:
                self._bind_governance(child)
            return
        if not isinstance(plugin, Stateful):
            return
        instance, number = "", 1
        while True:
            name = plugin_map_name(plugin.plugin_id, agent_id=self.agent_id, instance=instance)
            if not self.state.has(name) or self.state.owned(name) is plugin.state:
                break
            number += 1
            instance = str(number)
        plugin.declare_into(self.state, agent_id=self.agent_id, kind="governance", instance=instance)
