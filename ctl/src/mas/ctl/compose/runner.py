#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Compose runner — MAS + deployment → EffectiveBind + PlacementPlan."""

from __future__ import annotations

import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from mas.ctl.compile import load_overlays, merge_mas_overlays
from mas.ctl.compose.models import EffectiveBindManifest, ResolvedInfra
from mas.ctl.compose.pipeline import (
    PlacementPlan,
    compose_application,
    compose_effective_bind,
    compose_placement_from_deployment,
)
from mas.ctl.compose.placement_validate import validate_placement_strategy
from mas.ctl.deployment.load import load_deployment, resolve_runtime_id
from mas.ctl.infra.resolve import resolve_infra_refs
from mas.ctl.overrides import overrides_for_root
from mas.ctl.validate import validate_file, validation_enabled
from mas.ctl.workspace.config import (
    UserConfig,
    WorkspaceConfig,
    merge_infra_refs,
    merge_middleware_refs,
)
from mas.runtime.secrets import check_manifest
from mas.runtime.spec.source import load_yaml_mapping


def resolve_workspace_infra(
    workspace: WorkspaceConfig,
    *,
    anchor: Path,
    cli_refs: list[str],
    runtime_refs: list[str] | None = None,
    overrides: list[str] | None = None,
    middleware_refs: list[str] | None = None,
) -> ResolvedInfra:
    """Merge workspace, user-default and CLI infra refs, then resolve them."""
    user = UserConfig.load()
    merged_refs = merge_infra_refs(
        workspace_refs=workspace.effective_infra_refs,
        user_refs=[user.default_infra] if user.default_infra else [],
        cli_refs=list(cli_refs),
        workspace_found=workspace.found,
    )
    return resolve_infra_refs(
        merged_refs,
        anchor=anchor,
        workspace=workspace,
        user=user,
        interceptors=merge_middleware_refs(
            workspace_refs=workspace.middleware_refs,
            cli_refs=list(middleware_refs or []),
        ),
        runtime_refs=list(runtime_refs or []),
        overrides=list(overrides or []),
    )


def infra_cache_identity(resolved: ResolvedInfra, *, workspace_root: Path | None = None) -> dict[str, Any]:
    """The compiled infra a run sees: what it holds after resolution, never the files it came from.

    Everything that changes what a run sends or does is in it (the model mappings, ``generation``, the pipelines,
    the rows), so a changed model or limit changes the key. The paths of the refs, the token of one bind and the
    ``api_base`` of an endpoint are not: the same infra from another folder, or behind another URL, is the same infra.
    """
    data = asdict(resolved)
    for key in ("refs", "runtime_refs", "identity_scope", "issued"):
        data.pop(key, None)
    identity = _without_endpoints(data)
    lock_file = Path(workspace_root) / "mas.lock.yaml" if workspace_root is not None else None
    if lock_file is not None and lock_file.is_file():
        from mas.ctl.library.lock import read_lock

        pins = [
            {
                "source": item.source,
                "kind": item.kind,
                "name": item.name,
                "selector": item.selector,
                "version": item.version,
                "digest": item.digest,
            }
            for item in read_lock(lock_file).artifacts
        ]
        if pins:
            identity["artifact_pins"] = pins
    return identity


def _without_endpoints(value: Any) -> Any:
    """``value`` with every ``api_base`` key removed, at any depth (the URL is where a model is, not which one)."""
    if isinstance(value, dict):
        return {k: _without_endpoints(v) for k, v in value.items() if k != "api_base"}
    if isinstance(value, list):
        return [_without_endpoints(v) for v in value]
    return value


@dataclass
class ComposeRequest:
    manifest: Path
    workspace_root: Path | None = None
    deployment_path: Path | None = None
    overlay_ids: list[str] = field(default_factory=list)
    overlay_paths: list[Path] = field(default_factory=list)
    overrides: list[str] = field(default_factory=list)
    infra_refs: list[str] = field(default_factory=list)
    runtime_refs: list[str] = field(default_factory=list)
    middleware_refs: list[str] = field(default_factory=list)
    kernel_backend: str | None = None  # CLI override of deployment.spec.runtime_id
    validate: bool = True
    cache: Any = None


@dataclass
class ComposeResult:
    mas_id: str
    mas_config: dict[str, Any]
    effective_bind: dict[str, Any]
    placement_plan: dict[str, Any]
    deployment: dict[str, Any]
    infra_refs: list[str]
    bind: EffectiveBindManifest
    plan: PlacementPlan
    resolved_infra: ResolvedInfra | None = None


def _effective_bind_to_dict(bind: EffectiveBindManifest) -> dict[str, Any]:
    return {
        "mas_id": bind.mas_id,
        "spec_revision": bind.spec_revision,
        "runtime_id": bind.runtime_id,
        "deployment_name": bind.deployment_name,
        "bus_kind": bind.bus_kind,
        "agents": [asdict(a) for a in bind.agents],
        "global_infra": dict(bind.global_infra),
    }


def _placement_plan_to_dict(plan, *, mas_id: str, deployment_name: str) -> dict[str, Any]:
    return {
        "apiVersion": "placement/v1",
        "kind": "PlacementPlan",
        "metadata": {
            "mas_id": mas_id,
            "deployment": deployment_name,
            "strategy": plan.strategy,
        },
        "spec": {
            "agents": [
                {
                    "id": a.agent_id,
                    "manifest": a.manifest_path,
                    "placement": {"unit": a.placement_unit},
                    "bind_address": a.bind_address,
                }
                for a in plan.agents
            ],
            "bus": {"kind": plan.bus_kind, "routes": list(plan.routes)},
        },
    }


def compose_run(req: ComposeRequest) -> ComposeResult:
    """Compose application + deployment into ctl artifacts."""
    if req.validate and validation_enabled():
        validate_file(req.manifest, kind="mas").raise_if_failed()

    load_raw = req.cache.load_mapping if req.cache is not None else load_yaml_mapping

    def load_mapping(path: Path) -> dict[str, Any]:
        doc = load_raw(path)
        check_manifest(doc, source=str(path))
        return doc

    mas = load_mapping(req.manifest)
    mas, agent_patches = merge_mas_overlays(
        mas,
        load_overlays(req.overlay_paths, validate=req.validate, load=load_mapping),
        req.overrides,
        validate=req.validate,
    )
    if req.validate and validation_enabled():
        from mas.ctl.validate.deprecations import collect_workflow_deprecations

        for _path, msg in collect_workflow_deprecations(mas):
            print(f"warning: {msg}", file=sys.stderr)
    mas_id = mas.get("metadata", {}).get("name") or req.manifest.stem

    workspace = WorkspaceConfig.load(req.workspace_root or req.manifest.parent)
    resolved = resolve_workspace_infra(
        workspace,
        anchor=req.manifest.parent,
        cli_refs=list(req.infra_refs),
        runtime_refs=list(req.runtime_refs),
        overrides=list(overrides_for_root(tuple(req.overrides), "infra")),
        middleware_refs=list(req.middleware_refs),
    )
    if req.validate and validation_enabled():
        rows = [(f"endpoints.{k}", v) for k, v in resolved.applications.items()]
        rows += [(f"tool_servers[{k}]", v) for k, v in resolved.tool_server_registry.items()]
        from mas.ctl.infra.row_issue import row_issue

        for _path, row in rows:
            if (issue := row_issue(row)) is not None:
                raise RuntimeError(issue)

    if req.deployment_path:
        if req.validate and validation_enabled():
            validate_file(req.deployment_path, kind="deployment").raise_if_failed()
        deployment = load_mapping(req.deployment_path)
    else:
        deployment = load_deployment(
            manifest_dir=req.manifest.parent,
            deployment_name=workspace.deployment_name,
        )

    runtime_id = resolve_runtime_id(
        deployment=deployment,
        workspace=workspace,
        cli_override=req.kernel_backend,
    )
    spec = deployment.setdefault("spec", {})
    spec["runtime_id"] = runtime_id

    composed = compose_application(mas, mas_id=mas_id, overlay_ids=req.overlay_ids, agent_patches=agent_patches)
    plan = compose_placement_from_deployment(deployment, composed)
    validate_placement_strategy(plan.strategy)
    bind = compose_effective_bind(
        composed,
        resolved,
        plan,
        deployment_name=deployment.get("metadata", {}).get("name", "local-inproc"),
        mas_base_dir=req.manifest.parent,
    )

    return ComposeResult(
        mas_id=mas_id,
        mas_config=mas,
        effective_bind=_effective_bind_to_dict(bind),
        placement_plan=_placement_plan_to_dict(
            plan,
            mas_id=mas_id,
            deployment_name=deployment.get("metadata", {}).get("name", "local-inproc"),
        ),
        deployment=deployment,
        infra_refs=list(resolved.refs),
        resolved_infra=resolved,
        bind=bind,
        plan=plan,
    )
