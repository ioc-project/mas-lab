#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Compose pipeline models — mas-ctl output types (bind/v1, deployment/v1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from mas.ctl.deployment.runtime_id import DEFAULT_RUNTIME_ID

if TYPE_CHECKING:
    from mas.ctl.manifest.mas_agent_merge import MasIndex

# Literal must match DEFAULT_RUNTIME_ID (component-registry.yaml).
KernelBackendId = Literal["mas-runtime-py"]
RuntimeId = KernelBackendId
DeploymentStrategy = Literal["local-inproc", "local-multiprocess", "docker", "kubernetes"]
FrameworkAdapterId = Literal["native", "langgraph", "crewai"]
BusKind = Literal["inproc", "unix", "grpc", "k8s"]


@dataclass
class ComposedApplication:
    """MAS + overlays merged — ctl step 1 output."""

    mas_id: str
    config: dict[str, Any]
    spec_revision: str = ""
    overlay_ids: list[str] = field(default_factory=list)
    # Per-agent overlay patches to merge onto loaded Agent YAML. Not stored
    # on the MAS document; Form A rows stay {id, ref}.
    agent_patches: dict[str, dict[str, Any]] = field(default_factory=dict)
    _index: tuple[dict[str, Any], MasIndex] | None = field(default=None, init=False, repr=False, compare=False)

    def index(self) -> MasIndex:
        """What compiling an agent reads off ``config``, built on the first call and kept for the agents of the run.

        Built from ``config`` as it is now: a config that changes is replaced, not edited in place."""
        cached = self._index
        if cached is None or cached[0] is not self.config:
            from mas.ctl.manifest.mas_agent_merge import index_mas

            cached = self._index = (self.config, index_mas(self.config))
        return cached[1]


@dataclass
class ResolvedInfra:
    """Infra refs resolved — ctl step 2 output."""

    refs: list[str] = field(default_factory=list)
    llm_proxy: dict[str, Any] = field(default_factory=dict)
    llm_proxies: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_registry: dict[str, Any] = field(default_factory=dict)
    tool_server_registry: dict[str, Any] = field(default_factory=dict)
    artifact_libraries: dict[str, Any] = field(default_factory=dict)
    tool_pipeline: list[dict[str, Any]] = field(default_factory=list)
    #: The pipeline steps that apply to a send to a peer (``for`` names ``send``): where a ``fallback`` step's params
    #: come from.
    send_pipeline: list[dict[str, Any]] = field(default_factory=list)
    observability: dict[str, Any] = field(default_factory=dict)
    runtime_engine: dict[str, Any] = field(default_factory=dict)
    runtime_refs: list[str] = field(default_factory=list)
    applications: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Each agent on a Flavour chain: its chain (bind.agents.<id>.agent_comm, else bind.agent_comm), rows
    # bottom first as {row, type, params, usage, chain}, with its params overrides and {agent} applied;
    # agent_usage is what this deployment does with it (connect, listen).
    agent_chains: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    agent_usage: dict[str, list[str]] = field(default_factory=dict)
    # agent_input_chains is the chain a served agent receives its user input on (bind.agents.<id>.input).
    agent_input_chains: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    stacks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # The records of the ``Identity`` infra rows, by id: a scheme and its params (a secret one is a SecretRef).
    identities: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The rows of the ``LifecycleHook`` infra rows, by id, in order: ``{id, plugin, params, events, on_error, enabled}``
    # (secret params: SecretRefs). ``active_hooks`` is what the Flavour bound (``bind.hooks``, else every enabled row).
    hooks: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_hooks: list[dict[str, Any]] = field(default_factory=list)
    # The Application endpoint each agent's harness is attached at (``bind.agents.<id>.harness``).
    agent_harness: dict[str, str] = field(default_factory=dict)
    # One token per bind that uses identity: the wallets of two runs in one process never read each other's.
    identity_scope: str = ""
    # Per-agent secrets of the bound identity records: derived name -> (agent, base name). Ctl makes the missing ones.
    # What the identity schemes issued at the last bind: agent -> {identity id: subject}.
    issued: dict[str, dict[str, str]] = field(default_factory=dict)
    per_agent_secrets: dict[str, tuple[str, str]] = field(default_factory=dict)
    # The ``Sandbox`` infra rows, by name, and the row each agent runs its tool bodies in (``bind.sandbox`` and
    # ``bind.agents.<id>.sandbox``): an agent with no entry runs them unsandboxed, as before.
    sandboxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    agent_sandbox: dict[str, str] = field(default_factory=dict)
    # The ``Memory`` infra rows, by name: an address a Flavour's ``bind.memory`` can name with ``{row: NAME}``.
    memories: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Where each agent's named memories live (``bind.memory`` and ``bind.agents.<id>.memory``): agent -> memory name ->
    # a row (``url``, ``secret``, ``params``). A memory with no row lives at the default ``sqlite:`` address.
    agent_memory: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #: agent -> the memory names its own ``bind.agents.<id>.memory`` rows give (checked at compile)
    agent_memory_own: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # The policies of the ``Authorization`` infra rows, by id: a provider and its params.
    authorizations: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The ``Datastore`` rows (store name -> row; a password is a SecretRef).
    stores: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Flavour bind.llm / bind.tools default steps, and each agent's own when
    # bind.agents.<id>.llm / .tools names a stack (else the default).
    llm_stack: list[dict[str, Any]] = field(default_factory=list)
    tool_stack: list[dict[str, Any]] = field(default_factory=list)
    agent_llm_pipelines: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    agent_tool_pipelines: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


@dataclass
class AgentPlacement:
    agent_id: str
    manifest_path: str = ""
    placement_unit: str = "default"
    framework_adapter: FrameworkAdapterId = "native"
    bind_address: str = ""


@dataclass
class PlacementPlan:
    """Deployment manifest materialization — ctl step 3."""

    strategy: DeploymentStrategy = "local-inproc"
    runtime_id: RuntimeId = DEFAULT_RUNTIME_ID
    default_framework_adapter: FrameworkAdapterId = "native"
    agents: list[AgentPlacement] = field(default_factory=list)
    bus_kind: BusKind = "inproc"
    routes: list[dict[str, str]] = field(default_factory=list)


@dataclass
class AgentBindSlice:
    agent_id: str
    pattern_plugin_id: str = "react@v1"
    manifest_path: str = ""
    bind_address: str = ""
    framework_adapter: FrameworkAdapterId = "native"
    llm_ref: str = ""
    tools_ref: str = ""


@dataclass
class EffectiveBindManifest:
    """Generated bind artifact — sole input to kernel adapter."""

    mas_id: str
    spec_revision: str
    runtime_id: RuntimeId
    deployment_name: str
    agents: list[AgentBindSlice] = field(default_factory=list)
    bus_kind: BusKind = "inproc"
    global_infra: dict[str, str] = field(default_factory=dict)
    composed_application: ComposedApplication | None = None
    resolved_infra: ResolvedInfra | None = None
    mas_base_dir: Path | None = None
    experiment_default_model: str | None = None
    experiment_model_slots: dict[str, str] | None = None
    model_override: str | None = None
    hitl_mode: Literal["block", "auto"] = "block"
    flavour_spec: dict | None = None
    obs_config: Any | None = None
    obs_attach_plugins: bool = True
