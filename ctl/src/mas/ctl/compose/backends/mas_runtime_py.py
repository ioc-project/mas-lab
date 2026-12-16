#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Default OSS Python runtime — RuntimeInstance from EffectiveBind + resolved infra."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from mas.ctl.compose.models import AgentBindSlice, EffectiveBindManifest, KernelBackendId, ResolvedInfra
from mas.ctl.deployment.runtime_id import DEFAULT_RUNTIME_ID
from mas.runtime.driver.instance import RuntimeInstance


@dataclass
class MaterializedLocal:
    instances: dict[str, RuntimeInstance] = field(default_factory=dict)
    infra: ResolvedInfra | None = None


class MasRuntimePyKernelBackend:
    backend_id: KernelBackendId = DEFAULT_RUNTIME_ID  # type: ignore[assignment]

    def __init__(self, *, resolved_infra: ResolvedInfra | None = None) -> None:
        self._infra = resolved_infra

    def create_agent_runtime(self, bind: EffectiveBindManifest, agent_id: str) -> RuntimeInstance:
        from mas.ctl.executor.mas_session import agent_manifest_path, load_agent_manifest_from_bind
        from mas.ctl.session.bootstrap import (
            InstantiationOptions,
            hitl_contract_for_mode,
            instantiate_runtime,
        )

        slice_ = _find_agent(bind, agent_id)
        agent_manifest = load_agent_manifest_from_bind(bind, agent_id, resolved_infra=self._infra)
        manifest_path = agent_manifest_path(bind, agent_id) if agent_manifest is not None else None
        manifest_dir = manifest_path.parent if manifest_path else bind.mas_base_dir or Path.cwd()

        parent_model = None
        mas_config = bind.composed_application.config if bind.composed_application is not None else None
        if isinstance(mas_config, dict):
            from mas.runtime.spec.model_ref import primary_model_string

            parent_model = primary_model_string(mas_config)

        instance, _ = instantiate_runtime(
            InstantiationOptions(
                pattern_plugin_id=slice_.pattern_plugin_id,
                agent_manifest=agent_manifest,
                manifest_dir=manifest_dir,
                app_root=bind.mas_base_dir,
                resolved_infra=self._infra or ResolvedInfra(),
                parent_default_model=parent_model,
                experiment_default_model=bind.experiment_default_model,
                model_override=bind.model_override,
                experiment_model_slots=bind.experiment_model_slots,
                parent_spec=mas_config if isinstance(mas_config, dict) else None,
                hitl_contract=hitl_contract_for_mode(bind.hitl_mode),
                flavour_spec=bind.flavour_spec,
                obs_config=bind.obs_config,
                obs_attach_plugins=bind.obs_attach_plugins,
            ),
        )
        instance.driver.agent_id = agent_id
        return instance

    def materialize(
        self,
        bind: EffectiveBindManifest,
        plan,
        *,
        resolved_infra: ResolvedInfra | None = None,
    ) -> MaterializedLocal:
        infra = resolved_infra or self._infra
        backend = MasRuntimePyKernelBackend(resolved_infra=infra)
        instances = {a.agent_id: backend.create_agent_runtime(bind, a.agent_id) for a in bind.agents}
        from mas.ctl.compose.roster import fill_session_roster

        fill_session_roster(bind, instances)
        return MaterializedLocal(instances=instances, infra=infra)


def _find_agent(bind: EffectiveBindManifest, agent_id: str) -> AgentBindSlice:
    for agent in bind.agents:
        if agent.agent_id == agent_id:
            return agent
    raise KeyError(f"agent {agent_id!r} not in effective bind")
