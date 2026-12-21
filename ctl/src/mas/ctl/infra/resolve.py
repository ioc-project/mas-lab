#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Resolve infra/v1 refs to merged LLM proxy configuration."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.bind import refuse_retarget
from mas.ctl.infra.models import InfraManifest, ModelsSpec, ProxySpec, proxy_protocol_fields
from mas.ctl.libraries.bundles import list_manifest_libraries
from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
from mas.library.standard.lib.llm.library_models import load_library_model_catalogs
from mas.runtime import hostenv
from mas.runtime.layers.call_kinds import as_str_list
from mas.runtime.layers.pipeline import stamp_middleware_step
from mas.runtime.secrets import is_loopback_host, prepare_manifest
from mas.runtime.secrets.url import origin
from mas.runtime.spec.endpoint_usage import CONNECT, LISTEN, usage_modes
from mas.runtime.spec.schema_bindings_generated import INFRA_MIDDLEWARE_PATH_PARAM_KEYS
from mas.runtime.spec.source import load_yaml_file, resolve_ref_with_search
from mas.runtime.xdg import mas_infra_dir, mas_runtime_dir

logger = logging.getLogger(__name__)


def _infra_rows(spec: dict[str, Any]) -> dict[str, Any]:
    rows = {"proxy": spec.get("proxy")}
    for group in ("providers", "endpoints"):
        rows.update({f"{group}.{name}": row for name, row in (spec.get(group) or {}).items()})
    servers = [row for row in spec.get("tool_servers") or [] if isinstance(row, dict)]
    rows.update({f"tool_servers[{row.get('id')}]": row for row in servers})
    libraries = [row for row in spec.get("libraries") or [] if isinstance(row, dict)]
    rows.update({f"libraries[{row.get('id')}]": row for row in libraries})
    return rows


def _carry_mapping_overrides(before: dict[str, Any], after: dict[str, Any], merged: InfraManifest) -> None:
    """Give every LLM leaf the ``models.mappings`` an override added or changed.

    A leaf keeps its own copy of the mappings, taken before the overrides; the engine reads the leaf, so
    without this an override such as ``.infra.spec.models.mappings.m=azure/gpt-4o`` changes the merged view
    only and the model name goes out as written.
    """

    def mappings(document: dict[str, Any]) -> dict[str, Any]:
        models = (document.get("spec") or {}).get("models") or {}
        return dict(models.get("mappings") or {}) if isinstance(models, dict) else {}

    old, new = mappings(before), mappings(after)
    delta = {name: target for name, target in new.items() if old.get(name) != target}
    if delta:
        for leaf in merged.providers.values():
            leaf["mappings"] = {**dict(leaf.get("mappings") or {}), **delta}


def _refuse_override_retarget(before: dict[str, Any], after: dict[str, Any], overrides: Any) -> None:
    """A CLI ``--override`` that moves a row holding SecretRefs restates them among its own values."""
    from mas.runtime.spec.path_parser import parse_override

    values = [parse_override(source).value for source in overrides]
    old = _infra_rows(before)
    for label, row in _infra_rows(after).items():
        if isinstance(row, dict) and isinstance(old.get(label), dict):
            refuse_retarget(old[label], row, values, where=f"CLI overrides: spec.{label}")


class InfraResolveError(RuntimeError):
    """One or more infra refs or interceptors failed to load."""

    def __init__(self, errors: list[tuple[str, Exception]]) -> None:
        self.errors = list(errors)
        parts = [f"{ref!r}: {exc}" for ref, exc in self.errors]
        super().__init__("infra resolution failed: " + "; ".join(parts))


_LEAF_KINDS = {
    "LLMProxy",
    "LLMLocal",
    "InfraMiddleware",
    "ToolServerRegistry",
    "ArtifactLibraryRegistry",
    "PersonalSecrets",
    "Application",
    "ToolRegistry",
    "ToolProvider",
    "SecretsProvider",
    "Datastore",
    "RuntimeEngine",
    "Stack",
    "Identity",
    "Memory",
    "Authorization",
    "LifecycleHook",
}
_VALID_KINDS = _LEAF_KINDS | {"InfraBundle"}

_PROVIDER_KINDS = frozenset({"LLMProxy", "LLMLocal"})


def application_endpoint_usage(endpoint: dict[str, Any]) -> frozenset[str]:
    """The endpoint's usage modes (``connect``, ``listen``)."""
    usage = endpoint.get("usage")
    if usage is None:
        return frozenset((CONNECT,))
    try:
        return usage_modes(usage)
    except ValueError as exc:
        raise ValueError(f"Application endpoint {exc}") from None


def application_endpoint_is_used(endpoint: dict[str, Any]) -> bool:
    return CONNECT in application_endpoint_usage(endpoint)


def application_endpoint_is_deployed(endpoint: dict[str, Any]) -> bool:
    return LISTEN in application_endpoint_usage(endpoint)


def resolve_infra_refs(
    refs: list[str],
    *,
    overrides: list[str] | None = None,
    anchor: Path | None = None,
    workspace: WorkspaceConfig | None = None,
    user: UserConfig | None = None,
    interceptors: list[str] | None = None,
    runtime_refs: list[str] | None = None,
    catalog: bool = False,
) -> ResolvedInfra:
    """Load and merge infra manifests; populate ``ResolvedInfra.llm_proxy``.

    ``catalog=True`` loads only ``refs`` (bundle leaves expand). It does not
    prepend ``standard:local-tools`` or merge workspace interceptors / runtime.
    """
    from mas.ctl.workspace.config import (
        merge_middleware_refs,
    )
    from mas.runtime.spec.runtime_engine import merge_runtime_engine_layers

    ws = workspace or WorkspaceConfig.load(anchor)
    usr = user or UserConfig.load()
    effective = list(refs)
    if not effective:
        if ws.effective_infra_refs:
            effective = list(ws.effective_infra_refs)
        elif usr.default_infra:
            effective = [usr.default_infra]
        else:
            effective = ["standard:production"]

    root = resolution_anchor(anchor, ws)
    load_library_model_catalogs(root)  # the models the libraries describe, before a name is looked up

    merged = InfraManifest(name="merged")
    errors: list[tuple[str, Exception]] = []
    implicit_refs = [] if catalog else ["standard:local-tools"]
    refs_to_load = implicit_refs + [ref for ref in effective if ref not in implicit_refs]
    # The inline ``infra:`` block is the last config layer: after the workspace ``infra_refs`` files, but before
    # refs that replace them (CLI ``--infra-ref``, ``MAS_INFRA_REFS``, a bound list), which still win.
    layers: list[str | None] = list(refs_to_load)  # None marks the inline block
    if not catalog and ws.inline_infra:
        replaced = bool(refs) or ws.effective_infra_refs != ws.infra_refs
        layers.insert(len(implicit_refs) if replaced else len(layers), None)
    for ref in layers:
        try:
            if ref is None:
                merged = _merge(merged, _inline_infra_layer(ws))
            else:
                merged = _merge(merged, _load_ref(ref, anchor=root, workspace=ws, allow_runtime_engine=catalog))
        except Exception as exc:
            errors.append(("config.yaml infra:" if ref is None else ref, exc))

    if catalog:
        merged_interceptors = list(interceptors or [])
        runtime_effective = list(runtime_refs or [])
    else:
        merged_interceptors = merge_middleware_refs(
            workspace_refs=list(ws.middleware_refs),
            user_refs=list(usr.default_pipeline),
            cli_refs=list(interceptors or []),
        )
        runtime_effective = _effective_runtime_refs(ws, usr, runtime_refs)
    for ref in merged_interceptors:
        try:
            part = _load_ref(ref, anchor=root, workspace=ws)
            merged.pipeline = _merge_pipeline(merged.pipeline, part.pipeline)
        except Exception as exc:
            errors.append((ref, exc))
    runtime_engine: dict[str, Any] = dict(merged.runtime_engine)
    for ref in list(runtime_effective) if catalog else _runtime_layers(ws, usr, runtime_refs):
        try:
            part = (
                _inline_runtime_layer(ws)
                if ref is None
                else _load_runtime_ref(ref, anchor=root, workspace=ws).runtime_engine
            )
            runtime_engine = merge_runtime_engine_layers(runtime_engine, part)
        except Exception as exc:
            errors.append(("config.yaml runtime:" if ref is None else ref, exc))
    merged.runtime_engine = runtime_engine
    before_document = merged.to_document()
    if not errors:  # a ref that failed to load leaves the merged document incomplete
        try:
            _validate_infra(before_document, source="merged infra")
        except ValueError as exc:
            errors.append(("merged infra", exc))
    if overrides:
        from mas.ctl.overrides import apply_cli_overrides

        try:
            merged_document = apply_cli_overrides(before_document, tuple(overrides), root="infra")
            _refuse_override_retarget(before_document.get("spec") or {}, merged_document.get("spec") or {}, overrides)
            _validate_infra(merged_document, source="CLI overrides")
            merged = InfraManifest.from_document(prepare_manifest(merged_document))
        except ValueError as exc:
            raise InfraResolveError([*errors, ("CLI overrides", exc)]) from None
        _carry_mapping_overrides(before_document, merged_document, merged)
        for entry in merged.pipeline:
            entry["params"] = _resolve_pipeline_param_paths(dict(entry.get("params") or {}), anchor=root)
        for leaf in merged.providers.values():
            for entry in leaf.get("pipeline") or []:
                if isinstance(entry, dict):
                    entry["params"] = _resolve_pipeline_param_paths(
                        dict(entry.get("params") or {}),
                        anchor=root,
                    )
        runtime_engine = dict(merged.runtime_engine)

    if errors:
        for ref, exc in errors:
            logger.error("infra ref %r failed: %s", ref, exc)
        raise InfraResolveError(errors)

    llm = merged.to_llm_proxy_dict()
    cache_path = usr.cache_dir / "llm_cache.json"
    llm["cache_path"] = str(cache_path)
    from mas.runtime.layers.pipeline import (
        filter_pipeline_for_kind,
        split_pipeline_layers,
    )

    stamped = [stamp_middleware_step(step) for step in (llm.get("pipeline") or []) if isinstance(step, dict)]
    llm_shared = filter_pipeline_for_kind(stamped, "llm")
    tool_shared = filter_pipeline_for_kind(stamped, "tool")
    send_steps = filter_pipeline_for_kind(stamped, "send")
    if not catalog:
        _hydrate_pipeline_cache_paths(llm_shared, cache_path=cache_path)

    tool_server_registry = {
        str(item["id"]): dict(item) for item in merged.tool_servers if isinstance(item, dict) and item.get("id")
    }
    artifact_libraries = {
        str(item["id"]): dict(item) for item in merged.artifact_libraries if isinstance(item, dict) and item.get("id")
    }
    for row in tool_server_registry.values():
        if row.get("skills") is not None or row.get("prompts") is not None:
            raise ValueError(
                f"tool server {row.get('id')!r} cannot declare skills or prompts; "
                "point an ArtifactLibraryRegistry library at this id"
            )
    for row in artifact_libraries.values():
        server_id = str(row.get("tool_server") or "").strip()
        if server_id and server_id not in tool_server_registry:
            raise ValueError(f"artifact library {row.get('id')!r} points at unknown tool_server {server_id!r}")

    leaves = dict(merged.providers or {})
    if not leaves and llm.get("api_base"):
        name = str(merged.name or "").strip() or "default"
        leaf = {k: v for k, v in llm.items() if k not in {"pipeline", "cache_path", "tool_pipeline"}}
        leaves = {name: leaf}

    llm["pipeline"], leaves = _layer_pipelines(llm_shared, leaves, cache_path=cache_path, hydrate=not catalog)
    if catalog and not leaves:
        llm["pipeline"] = list(llm_shared)  # a listed ref has no leaf to clone its destination steps onto
    tool_common, tool_cloned = split_pipeline_layers(tool_shared)
    if tool_server_registry:
        for server in tool_server_registry.values():
            own = [stamp_middleware_step(step) for step in (server.get("pipeline") or []) if isinstance(step, dict)]
            server["pipeline"] = tool_cloned + filter_pipeline_for_kind(own, "tool")
    else:
        tool_common = _merge_pipeline(tool_common, tool_cloned)

    return ResolvedInfra(
        refs=effective,
        llm_proxy=llm,
        llm_proxies=leaves,
        tool_server_registry=tool_server_registry,
        artifact_libraries=artifact_libraries,
        tool_pipeline=tool_common,
        send_pipeline=send_steps,
        observability={},
        runtime_engine=dict(runtime_engine),
        runtime_refs=list(runtime_effective),
        applications=dict(merged.applications),
        stacks=dict(merged.stacks),
        identities={rid: dict(row) for rid, row in merged.identities.items()},
        sandboxes={name: dict(row) for name, row in merged.sandboxes.items()},
        memories={name: dict(row) for name, row in merged.memories.items()},
        authorizations={pid: dict(row) for pid, row in merged.authorizations.items()},
        hooks={hid: dict(row) for hid, row in merged.hooks.items()},
        stores={name: dict(row) for name, row in merged.stores.items()},
    )


def resolve_runtime_engine(
    runtime_refs: list[str] | None = None,
    *,
    anchor: Path | None = None,
    workspace: WorkspaceConfig | None = None,
    user: UserConfig | None = None,
) -> dict[str, Any]:
    """The merged RuntimeEngine settings alone: workspace ``runtime_refs`` (or ``MAS_RUNTIME_REFS``), the user
    default, then ``runtime_refs`` (the CLI). The same merge as ``ResolvedInfra.runtime_engine``; a bad ref raises."""
    from mas.runtime.spec.runtime_engine import merge_runtime_engine_layers

    ws = workspace or WorkspaceConfig.load(anchor)
    usr = user or UserConfig.load()
    layers = _runtime_layers(ws, usr, runtime_refs)
    if not layers:
        return {}
    root = resolution_anchor(anchor, ws) if any(layers) else None
    engine: dict[str, Any] = {}
    for ref in layers:
        part = (
            _inline_runtime_layer(ws)
            if ref is None
            else _load_runtime_ref(ref, anchor=root, workspace=ws).runtime_engine
        )
        engine = merge_runtime_engine_layers(engine, part)
    return engine


def _effective_runtime_refs(ws: WorkspaceConfig, usr: UserConfig, cli_refs: list[str] | None) -> list[str]:
    from mas.ctl.workspace.config import merge_runtime_refs

    return merge_runtime_refs(
        workspace_refs=ws.effective_runtime_refs,
        user_refs=[usr.default_runtime] if usr.default_runtime else [],
        cli_refs=list(cli_refs or []),
        workspace_found=ws.found,
    )


def _runtime_layers(ws: WorkspaceConfig, usr: UserConfig, cli_refs: list[str] | None) -> list[str | None]:
    """The RuntimeEngine layers in merge order, ``None`` standing for the inline ``runtime:`` block.

    Order: the workspace and user refs, the inline block, then the CLI refs. A ``MAS_RUNTIME_REFS`` list replaces
    the workspace refs and is a last-minute override, so the inline block goes under it.
    """
    full = _effective_runtime_refs(ws, usr, cli_refs)
    if not ws.inline_runtime:
        return list(full)
    base = _effective_runtime_refs(ws, usr, [])
    tail = [ref for ref in full if ref not in base]
    if ws.effective_runtime_refs != ws.runtime_refs:
        return [None, *base, *tail]
    return [*base, None, *tail]


def _inline_runtime_layer(ws: WorkspaceConfig) -> dict[str, Any]:
    from mas.runtime.spec.runtime_engine import normalize_runtime_engine_spec

    return normalize_runtime_engine_spec(prepare_manifest(ws.inline_runtime, source="config.yaml: runtime"))


_INLINE_INFRA_REFUSED = ("includes", "entries", "proxy", "server", "runtime_engine")


def _inline_infra_layer(ws: WorkspaceConfig) -> InfraManifest:
    """The ``infra:`` block of ``config.yaml`` as one more layer of the same merge as the ``infra_refs`` files."""
    spec = ws.inline_infra
    refused = [key for key in _INLINE_INFRA_REFUSED if key in spec]
    if refused:
        raise ValueError(
            f"{', '.join(refused)} cannot be written in config.yaml infra:; use infra_refs, `providers` or `runtime:`"
        )
    document = {"apiVersion": "infra/v1", "kind": "InfraBundle", "metadata": {"name": "config.yaml"}, "spec": spec}
    return InfraManifest.from_document(prepare_manifest(document, source="config.yaml: infra"))


def _load_runtime_ref(ref: str, *, anchor: Path, workspace: WorkspaceConfig) -> InfraManifest:
    path = _resolve_ref_path(ref, anchor=anchor, workspace=workspace, runtime=True)
    manifest = _load_file(path, workspace=workspace, allow_runtime_engine=True)
    if manifest.kind != "RuntimeEngine":
        raise ValueError(f"{path}: expected kind RuntimeEngine, got {manifest.kind!r}")
    return manifest


def _load_ref(
    ref: str,
    *,
    anchor: Path,
    workspace: WorkspaceConfig,
    allow_runtime_engine: bool = False,
) -> InfraManifest:
    if ref.startswith(("http://", "https://")):
        is_local = is_loopback_host(origin(ref)[1])
        return InfraManifest(
            name=f"inline:{ref}",
            kind="LLMLocal" if is_local else "LLMProxy",
            proxy=ProxySpec(api_base=ref),
        )

    path = _resolve_ref_path(ref, anchor=anchor, workspace=workspace)
    return _load_file(path, workspace=workspace, allow_runtime_engine=allow_runtime_engine)


def resolution_anchor(anchor: Path | None, workspace: WorkspaceConfig) -> Path:
    """Directory used to resolve relative infra refs (never the process CWD alone)."""
    if anchor is not None:
        return Path(anchor).expanduser().resolve()
    if workspace.root:
        return workspace.root.resolve()
    raise InfraResolveError(
        [
            (
                "<anchor>",
                ValueError(
                    "infra resolution requires anchor= (MAS or agent app root) or a "
                    "workspace with a discovered root (config.yaml); relative refs are "
                    "not resolved from the process working directory"
                ),
            )
        ]
    )


def _resolve_ref_path(ref: str, *, anchor: Path, workspace: WorkspaceConfig, runtime: bool = False) -> Path:
    """Resolve an infra ref (or, with ``runtime``, a RuntimeEngine ref) to a file."""
    if ":" in ref and "://" not in ref:
        lib_path = workspace.resolve_library_path(ref)
        if lib_path is not None:
            return lib_path
        bundle_path = _entry_point_bundle_path(ref)
        if bundle_path is not None:
            return bundle_path

    candidate = Path(ref).expanduser()
    if candidate.is_absolute() and candidate.is_file():
        return candidate.resolve()

    # Relative refs are resolved from the manifest/workspace anchor only.
    anchored = anchor / candidate
    if anchored.is_file():
        return anchored.resolve()

    return resolve_ref_with_search(
        ref,
        anchor,
        search_dirs=(_runtime_search_dirs if runtime else _infra_search_dirs)(anchor, workspace),
    )


def _runtime_search_dirs(anchor: Path, workspace: WorkspaceConfig) -> list[Path]:
    dirs: list[Path] = []
    if workspace.root:
        dirs.append(workspace.root)
        dirs.append(workspace.root / "runtime")
        dirs.append(workspace.root / "config" / "runtime")
    dirs.extend(
        [
            anchor,
            anchor.parent,
            mas_runtime_dir(),
        ]
    )
    return dirs


def _infra_search_dirs(anchor: Path, workspace: WorkspaceConfig) -> list[Path]:
    dirs: list[Path] = []
    if workspace.root:
        # Workspace refs like ``standard:openai`` resolve from workspace root.
        dirs.append(workspace.root)
        dirs.append(workspace.root / "infra")
        dirs.append(workspace.root / "config" / "infra")
    dirs.extend(
        [
            anchor,
            anchor.parent,
            mas_infra_dir(),
        ]
    )
    return dirs


def _entry_point_bundle_path(ref: str) -> Path | None:
    if ":" not in ref:
        return None
    lib_name, bundle_name = ref.split(":", 1)
    libs = list_manifest_libraries()
    pkg = libs.get(lib_name)
    if pkg:
        path = _bundle_path_in_package(pkg, lib_name, bundle_name)
        if path is not None:
            return path

    mas_lab = hostenv.get("MAS_LAB_ROOT")
    if mas_lab:
        rel = bundle_name.replace(":", "/")
        for root in (
            Path(mas_lab) / "library-standard" / "src" / "mas" / "library" / "standard" / "libs" / lib_name,
            Path(mas_lab) / "library-standard" / "libs" / lib_name,
        ):
            for candidate in (root / f"{rel}.yaml", root / rel / "bundle.yaml"):
                if candidate.is_file():
                    return candidate.resolve()
    return None


def _bundle_path_in_package(pkg: str, lib_name: str, bundle_name: str) -> Path | None:
    try:
        from importlib.resources import as_file, files

        rel = bundle_name.replace(":", "/")
        bundle_path = files(pkg) / "libs" / lib_name / f"{rel}.yaml"
        with as_file(bundle_path) as p:
            path = Path(p)
            if path.is_file():
                return path.resolve()
    except Exception:
        return None
    return None


def _validate_infra(document: dict[str, Any], *, source: str) -> None:
    from mas.ctl.validate import validate_data, validation_enabled

    if validation_enabled():
        spec = {k: v for k, v in (document.get("spec") or {}).items() if k != "runtime_engine"}  # checked per layer
        document = {**document, "spec": spec}
        validate_data(document, source=source, kind="infra", resolve_refs=False).raise_if_failed()


def _load_file(
    path: Path,
    *,
    workspace: WorkspaceConfig,
    _seen: frozenset[Path] | None = None,
    allow_runtime_engine: bool = False,
) -> InfraManifest:
    path = path.resolve()
    seen = (_seen or frozenset()) | {path}
    from mas.runtime.spec.batch_cache import current_batch_cache

    cache = current_batch_cache()
    data = cache.load_yaml(path) if cache is not None else load_yaml_file(path)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected mapping")
    if data.get("kind") == "RuntimeEngine":  # a layer is whole; the other kinds are checked once merged
        _validate_infra(data, source=str(path))
    data = prepare_manifest(data)
    kind = data.get("kind", "")
    if kind not in _VALID_KINDS:
        raise ValueError(f"{path}: unsupported kind {kind!r}")

    if kind == "InfraBundle":
        parts: list[InfraManifest] = []
        spec = data.get("spec") or {}
        pipeline: list[dict[str, Any]] = []
        entries = spec.get("entries")
        if isinstance(entries, list) and entries:
            wrap_jobs: list[tuple[tuple[str, ...], list[dict[str, Any]]]] = []
            loaded_by_id: dict[str, InfraManifest] = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                ref = entry.get("ref")
                if not ref:
                    continue
                child_path = _resolve_ref_path(str(ref), anchor=path.parent, workspace=workspace)
                if child_path in seen:
                    raise ValueError(f"circular InfraBundle reference: {path} -> {child_path}")
                loaded = _load_file(
                    child_path, workspace=workspace, _seen=seen, allow_runtime_engine=allow_runtime_engine
                )
                wraps_ids = tuple(as_str_list(entry.get("wraps")))
                entry_steps = [
                    _resolve_pipeline_entry(step, anchor=path.parent, workspace=workspace)
                    for step in entry.get("pipeline") or []
                ]
                eid = str(entry.get("id") or "").strip()
                if eid:
                    loaded_by_id[eid] = loaded
                if wraps_ids and not _connection_leaves(loaded):
                    wrap_jobs.append((wraps_ids, list(loaded.pipeline) + entry_steps))
                    loaded.pipeline = []
                elif entry_steps and _connection_leaves(loaded):
                    loaded.pipeline = _merge_pipeline(loaded.pipeline, entry_steps)
                else:
                    pipeline.extend(entry_steps)
                parts.append(loaded)
            for wrap_ids, wrap_steps in wrap_jobs:
                attached = False
                for eid in wrap_ids:
                    target = loaded_by_id.get(eid)
                    if target is None:
                        continue
                    if _connection_leaves(target):
                        target.pipeline = _merge_pipeline(target.pipeline, wrap_steps)
                    else:
                        pipeline.extend(wrap_steps)
                    attached = True
                if not attached:
                    pipeline.extend(wrap_steps)
        else:
            for entry in spec.get("pipeline") or []:
                pipeline.append(_resolve_pipeline_entry(entry, anchor=path.parent, workspace=workspace))
            for ref in spec.get("includes", []):
                child = _resolve_ref_path(str(ref), anchor=path.parent, workspace=workspace)
                if child in seen:
                    raise ValueError(f"circular InfraBundle reference: {path} -> {child}")
                parts.append(
                    _load_file(child, workspace=workspace, _seen=seen, allow_runtime_engine=allow_runtime_engine)
                )
        merged = _merge_many(parts)
        merged.pipeline = _merge_pipeline(merged.pipeline, pipeline)
        meta = data.get("metadata") or {}
        merged.name = meta.get("name", path.stem)
        merged.kind = "InfraBundle"
        return merged

    if kind == "RuntimeEngine":
        if not allow_runtime_engine:
            raise ValueError(
                f"{path}: RuntimeEngine must be listed in workspace runtime_refs, "
                "$XDG_CONFIG_HOME/mas/runtime/, or --runtime-ref — not infra_refs"
            )
        from mas.runtime.spec.runtime_engine import normalize_runtime_engine_spec

        spec = data.get("spec") or {}
        return InfraManifest(
            name=str((data.get("metadata") or {}).get("name", path.stem)),
            kind=kind,
            runtime_engine=normalize_runtime_engine_spec(spec if isinstance(spec, dict) else {}),
            raw=data,
        )

    if kind == "Stack":
        spec = data.get("spec") or {}
        raw_layers = spec.get("layers") if spec.get("layers") is not None else spec.get("pipeline")
        where = str((data.get("metadata") or {}).get("name") or path.stem)
        steps: list[dict[str, Any]] = []
        for item in raw_layers or []:
            if isinstance(item, dict):
                steps.append(stamp_middleware_step(item))
        return InfraManifest(name=where, kind=kind, pipeline=steps, raw=data, stacks={where: list(steps)})

    if kind == "InfraMiddleware":
        spec = data.get("spec") or {}
        params = _resolve_pipeline_param_paths(dict(spec.get("params") or {}), anchor=path.parent)
        step = {
            "layer": spec.get("layer") or path.stem.replace("-", "_"),
            "params": params,
        }
        for key in ("id", "enabled", "priority"):
            if key in spec:
                step[key] = spec[key]
        if "for" in spec:
            step["for"] = spec["for"]
        if "per" in spec:
            step["per"] = spec["per"]
        return InfraManifest(
            name=str((data.get("metadata") or {}).get("name", path.stem)),
            kind=kind,
            pipeline=[stamp_middleware_step(step)],
            raw=data,
        )

    return InfraManifest.from_document(data)


def _merge(a: InfraManifest, b: InfraManifest) -> InfraManifest:
    return _merge_many([a, b])


def _connection_leaves(m: InfraManifest) -> dict[str, dict[str, Any]]:
    """LLMProxy / LLMLocal leaves that declare an endpoint or a key (not policy overlays).

    A leaf with a key and no ``api_base`` is a connection too: its address comes from ``OPENAI_BASE_URL``
    or the provider default.
    """
    if m.providers:
        return {
            str(name).strip(): dict(leaf)
            for name, leaf in m.providers.items()
            if str(name).strip() and (str((leaf or {}).get("api_base") or "").strip() or (leaf or {}).get("api_key"))
        }
    if m.kind in _PROVIDER_KINDS and (m.proxy.api_base or m.proxy.api_key):
        name = str(m.name or "").strip() or "default"
        return {name: m.to_leaf_dict()}
    return {}


def _merge_many(parts: list[InfraManifest]) -> InfraManifest:
    if not parts:
        return InfraManifest(name="empty")
    proxy = ProxySpec()
    allowed: list[str] = []
    seen_allowed: set[str] = set()
    mappings: dict[str, str] = {}
    served: dict[str, dict[str, Any]] = {}
    router: dict[str, Any] = {}
    generation: dict[str, Any] = {}
    default_llm: str | None = None
    default_embed: str | None = None
    model_access: dict[str, Any] = {}
    protocol = ""
    applications: dict[str, dict[str, Any]] = {}
    pipeline: list[dict[str, Any]] = []
    runtime_engine: dict[str, Any] = {}
    tool_servers_by_id: dict[str, dict[str, Any]] = {}
    tool_server_order: list[str] = []
    artifact_libraries_by_id: dict[str, dict[str, Any]] = {}
    artifact_library_order: list[str] = []
    providers: dict[str, dict[str, Any]] = {}
    stacks: dict[str, list[dict[str, Any]]] = {}
    identities: dict[str, dict[str, Any]] = {}
    sandboxes: dict[str, dict[str, Any]] = {}
    memories: dict[str, dict[str, Any]] = {}
    authorizations: dict[str, dict[str, Any]] = {}
    hooks: dict[str, dict[str, Any]] = {}
    stores: dict[str, dict[str, Any]] = {}
    name = parts[-1].name

    from mas.runtime.spec.runtime_engine import merge_runtime_engine_layers

    for m in parts:
        if m.runtime_engine:
            runtime_engine = merge_runtime_engine_layers(runtime_engine, m.runtime_engine)
        generation.update(m.models.generation)
        if m.models.default_llm:
            default_llm = m.models.default_llm
        if m.models.default_embed:
            default_embed = m.models.default_embed
        model_access.update(m.model_access)
        for server in m.tool_servers:
            sid = str(server.get("id") or "").strip()
            if not sid:
                continue
            if sid not in tool_servers_by_id:
                tool_server_order.append(sid)
            previous = tool_servers_by_id.get(sid) or {}
            tool_servers_by_id[sid] = {**previous, **server}
            refuse_retarget(previous, tool_servers_by_id[sid], server, where=f"tool server {sid!r}")
        for library in m.artifact_libraries:
            lid = str(library.get("id") or "").strip()
            if not lid:
                continue
            if lid not in artifact_libraries_by_id:
                artifact_library_order.append(lid)
            previous_lib = artifact_libraries_by_id.get(lid) or {}
            artifact_libraries_by_id[lid] = {**previous_lib, **library}
        applications.update(m.applications)
        identities.update(m.identities)
        sandboxes.update(m.sandboxes)
        memories.update(m.memories)
        authorizations.update(m.authorizations)
        hooks.update(m.hooks)
        stores.update(m.stores)  # a later row of the same name replaces the earlier one
        if m.kind in {"Identity", "Sandbox", "Memory", "Authorization", "LifecycleHook", "Datastore"}:
            continue
        if m.kind == "Stack" or m.stacks:
            stacks.update(m.stacks or {str(m.name): list(m.pipeline)})
            if m.kind == "Stack":
                continue

        leaves = _connection_leaves(m)
        if leaves:
            # LLMProxy interceptors stay on that leaf. An already-merged bundle
            # (incremental _merge) keeps spec.pipeline as the shared wrap.
            if m.kind in _PROVIDER_KINDS:
                own_pipeline = [dict(step) for step in (m.pipeline or []) if isinstance(step, dict)]
            else:
                own_pipeline = []
                pipeline = _merge_pipeline(pipeline, m.pipeline)
            for leaf_name, leaf in leaves.items():
                existing = providers.get(leaf_name)
                stored = dict(leaf)
                same_endpoint = existing is not None and bool(proxy.api_base)
                replacing_seed = same_endpoint and existing.get("api_base") == proxy.api_base
                if existing is not None:
                    # Later file of the same name replaces the earlier one (D1).
                    logger.info(
                        "LLMProxy %r listed twice; later file replaces api_base/api_key, allowed, and steps",
                        leaf_name,
                    )
                leaf_steps = list(stored.get("pipeline") or [])
                if own_pipeline:
                    leaf_steps = _merge_pipeline(leaf_steps, own_pipeline)
                if leaf_steps:
                    stored["pipeline"] = leaf_steps
                providers[leaf_name] = stored
                if not proxy.api_base or replacing_seed:
                    if replacing_seed:
                        seen_allowed.clear()
                        allowed.clear()
                        mappings.clear()
                        served.clear()
                        router.clear()
                    from mas.runtime.secrets.ref import parse_secret_ref_optional

                    proxy = ProxySpec(
                        api_base=str(leaf.get("api_base") or ""),
                        api_key=parse_secret_ref_optional(leaf.get("api_key"), field="api_key"),
                        timeout=float(leaf["timeout"]) if leaf.get("timeout") is not None else None,
                        extras=proxy_protocol_fields(leaf),
                    )
                    if leaf.get("protocol"):
                        protocol = str(leaf.get("protocol") or "")
                    for item in leaf.get("allowed") or []:
                        if item not in seen_allowed:
                            seen_allowed.add(item)
                            allowed.append(item)
                    mappings.update(dict(leaf.get("mappings") or {}))
                    served.update({str(r["model"]): dict(r) for r in leaf.get("served") or []})
                    router.update(leaf.get("router") or {})
            continue

        pipeline = _merge_pipeline(pipeline, m.pipeline)
        # Policy overlay (generation, timeout, mappings) — not a second connection.
        if m.proxy.timeout is not None:
            proxy = ProxySpec(
                api_base=proxy.api_base,
                api_key=proxy.api_key,
                timeout=m.proxy.timeout,
                extras={**proxy.extras, **m.proxy.extras},
            )
        for item in m.models.allowed:
            if item not in seen_allowed:
                seen_allowed.add(item)
                allowed.append(item)
        mappings.update(m.models.mappings)
        served.update({str(r["model"]): dict(r) for r in m.models.served})
        if m.models.router:
            router = dict(m.models.router)  # the last router named wins, like any policy of the stack
        if m.protocol:
            protocol = m.protocol

    return InfraManifest(
        name=name,
        kind="InfraBundle" if len(parts) > 1 else parts[0].kind,
        proxy=proxy,
        models=ModelsSpec(
            allowed=allowed,
            default_llm=default_llm,
            default_embed=default_embed,
            mappings=mappings,
            served=list(served.values()),
            router=router,
            generation=generation,
        ),
        model_access=model_access,
        protocol=protocol,
        pipeline=pipeline,
        runtime_engine=runtime_engine,
        tool_servers=[tool_servers_by_id[sid] for sid in tool_server_order],
        artifact_libraries=[artifact_libraries_by_id[lid] for lid in artifact_library_order],
        applications=applications,
        providers=providers,
        stacks=stacks,
        identities=identities,
        sandboxes=sandboxes,
        memories=memories,
        authorizations=authorizations,
        hooks=hooks,
        stores=stores,
    )


def _resolve_pipeline_param_paths(params: dict[str, Any], *, anchor: Path) -> dict[str, Any]:
    out = dict(params)
    for key in INFRA_MIDDLEWARE_PATH_PARAM_KEYS:
        value = out.get(key)
        if not isinstance(value, str):
            continue
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = (anchor / candidate).resolve()
        out[key] = str(candidate)
    return out


def _resolve_pipeline_entry(
    entry: Any,
    *,
    anchor: Path,
    workspace: WorkspaceConfig,
) -> dict[str, Any]:
    if isinstance(entry, str):
        child_path = _resolve_ref_path(entry, anchor=anchor, workspace=workspace)
        loaded = _load_file(child_path, workspace=workspace)
        if loaded.pipeline:
            step = dict(loaded.pipeline[0])
            step["params"] = _resolve_pipeline_param_paths(
                dict(step.get("params") or {}),
                anchor=child_path.parent,
            )
            return stamp_middleware_step(step)
        return stamp_middleware_step({"layer": entry.split(":")[-1].replace("-", "_"), "params": {}})
    if isinstance(entry, dict):
        if "ref" in entry:
            return _resolve_pipeline_entry(str(entry["ref"]), anchor=anchor, workspace=workspace)
        mid = entry.get("layer") or entry.get("id")
        params = _resolve_pipeline_param_paths(dict(entry.get("params") or {}), anchor=anchor)
        step: dict[str, Any] = {"params": params}
        if mid:
            step["layer"] = mid
        for key in ("id", "enabled", "for", "per", "priority"):
            if key in entry:
                step[key] = entry[key]
        return stamp_middleware_step(step)
    raise ValueError(f"invalid pipeline entry: {entry!r}")


def _merge_pipeline(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return list(a) + list(b)


def _layer_pipelines(
    shared: list[dict[str, Any]],
    leaves: dict[str, dict[str, Any]],
    *,
    cache_path: Path,
    hydrate: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Cache is common; remaining steps instantiate in front of each leaf."""
    from mas.runtime.layers.pipeline import (
        filter_pipeline_for_kind,
        is_cache_middleware,
        split_pipeline_layers,
        stamp_middleware_step,
    )

    common, cloned = split_pipeline_layers(shared)
    layered: dict[str, dict[str, Any]] = {}
    for name, leaf in leaves.items():
        stored = dict(leaf)
        own = filter_pipeline_for_kind(
            [stamp_middleware_step(step) for step in (stored.get("pipeline") or []) if isinstance(step, dict)],
            "llm",
        )
        if hydrate:
            _hydrate_pipeline_cache_paths(own, cache_path=cache_path)
        own_common, own_rest = split_pipeline_layers(own)
        if own_common and not any(is_cache_middleware(step) for step in common):
            common = _merge_pipeline(common, own_common)
        stored["pipeline"] = cloned + own_rest
        stored["name"] = name
        layered[name] = stored
    return common, layered


def _hydrate_pipeline_cache_paths(pipeline: list[dict[str, Any]], *, cache_path: Path) -> None:
    from mas.runtime.layers.pipeline import is_cache_middleware

    for entry in pipeline:
        if not is_cache_middleware(entry):
            continue
        params = entry.setdefault("params", {})
        if not params.get("cache_path"):
            params["cache_path"] = str(cache_path)


def leaf_api_key_ref(llm_proxy: dict[str, Any]) -> Any:
    """SecretRef for a leaf; else the protocol's default_secret when the leaf talks to that protocol's own
    default endpoint; ``None`` for a leaf on another host with no key of its own."""
    from mas.runtime.secrets.ref import parse_secret_ref_optional

    ref = parse_secret_ref_optional(llm_proxy.get("api_key"), field="api_key")
    if ref is not None:
        return ref
    from mas.runtime.registry.llm_provider_registry import (
        default_secret_for,
        leaf_api_base,
        llm_provider_class,
        protocol_kind_from_infra,
    )

    kind = protocol_kind_from_infra(llm_proxy)
    try:
        cls = llm_provider_class(kind)
    except Exception:
        return None
    return default_secret_for(cls, leaf_api_base(llm_proxy))
