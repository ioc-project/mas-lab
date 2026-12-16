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
from mas.runtime import hostenv
from mas.runtime.engine.call_kinds import as_str_list, read_aliased_field
from mas.runtime.engine.infra_chain import BidirectionalInfraPipeline
from mas.runtime.engine.infra_pipeline import stamp_middleware_step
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
    "Infrastructure",
    "LLMProxy",
    "LLMLocal",
    "InfraMiddleware",
    "InfraInterceptor",
    "ToolServerRegistry",
    "PersonalSecrets",
    "Application",
    "ToolRegistry",
    "ToolProvider",
    "SecretsProvider",
    "Datastore",
    "RuntimeEngine",
    "Stack",
    "Identity",
    "Authorization",
}
_VALID_KINDS = _LEAF_KINDS | {"InfraBundle"}

_PROVIDER_KINDS = frozenset({"LLMProxy", "LLMLocal", "Infrastructure"})


def application_endpoint_usage(endpoint: dict[str, Any]) -> frozenset[str]:
    """The endpoint's usage modes (``connect``, ``listen``), preserving legacy ``expose``.

    Deprecated values (``use``, ``deploy``, ``use-and-deploy``) are read as
    their replacements; ``mas-ctl validate`` and compose warn about them.
    """
    usage = endpoint.get("usage")
    if usage is None:
        return frozenset((CONNECT, LISTEN)) if endpoint.get("expose") is True else frozenset((CONNECT,))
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
        merge_infra_interceptors,
        merge_runtime_refs,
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

    merged = InfraManifest(name="merged")
    errors: list[tuple[str, Exception]] = []
    implicit_refs = [] if catalog else ["standard:local-tools"]
    refs_to_load = implicit_refs + [ref for ref in effective if ref not in implicit_refs]
    for ref in refs_to_load:
        try:
            part = _load_ref(ref, anchor=root, workspace=ws, allow_runtime_engine=catalog)
            merged = _merge(merged, part)
        except Exception as exc:
            errors.append((ref, exc))

    if catalog:
        merged_interceptors = list(interceptors or [])
        runtime_effective = list(runtime_refs or [])
    else:
        merged_interceptors = merge_infra_interceptors(
            workspace_interceptors=list(ws.infra_interceptors),
            user_refs=list(usr.default_pipeline),
            cli_interceptors=list(interceptors or []),
        )
        runtime_effective = merge_runtime_refs(
            workspace_refs=ws.effective_runtime_refs,
            user_refs=[usr.default_runtime] if usr.default_runtime else [],
            cli_refs=list(runtime_refs or []),
            workspace_found=ws.found,
        )
    for ref in merged_interceptors:
        try:
            part = _load_ref(ref, anchor=root, workspace=ws)
            merged.pipeline = _merge_pipeline(merged.pipeline, part.pipeline)
        except Exception as exc:
            errors.append((ref, exc))
    runtime_engine: dict[str, Any] = dict(merged.runtime_engine)
    for ref in runtime_effective:
        try:
            part = _load_runtime_ref(ref, anchor=root, workspace=ws)
            runtime_engine = merge_runtime_engine_layers(runtime_engine, part.runtime_engine)
        except Exception as exc:
            errors.append((ref, exc))

    merged.runtime_engine = runtime_engine
    if overrides:
        from mas.ctl.overrides import apply_cli_overrides
        from mas.ctl.validate import validate_data

        before_document = merged.to_document()
        try:
            merged_document = apply_cli_overrides(before_document, tuple(overrides), root="infra")
            _refuse_override_retarget(before_document.get("spec") or {}, merged_document.get("spec") or {}, overrides)
            validate_data(merged_document, source="CLI overrides", kind="infra").raise_if_failed()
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
    from mas.runtime.engine.infra_pipeline import (
        filter_pipeline_for_kind,
        split_pipeline_layers,
    )

    stamped = [stamp_middleware_step(step) for step in (llm.get("pipeline") or []) if isinstance(step, dict)]
    llm_shared = filter_pipeline_for_kind(stamped, "llm")
    tool_shared = filter_pipeline_for_kind(stamped, "tool")
    if not catalog:
        _hydrate_pipeline_cache_paths(llm_shared, cache_path=cache_path)

    tool_server_registry = {
        str(item["id"]): dict(item) for item in merged.tool_servers if isinstance(item, dict) and item.get("id")
    }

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
        tool_pipeline=tool_common,
        observability={},
        runtime_engine=dict(runtime_engine),
        runtime_refs=list(runtime_effective),
        applications=dict(merged.applications),
        stacks=dict(merged.stacks),
        identities={rid: dict(row) for rid, row in merged.identities.items()},
        sandboxes={name: dict(row) for name, row in merged.sandboxes.items()},
        authorizations={pid: dict(row) for pid, row in merged.authorizations.items()},
    )


def bidirectional_pipeline_for(
    llm_proxy: dict[str, Any],
    *,
    handlers: dict[str, Any] | None = None,
) -> BidirectionalInfraPipeline:
    """Build a bidirectional infra chain from a resolved ``llm_proxy`` dict."""
    steps = list(llm_proxy.get("pipeline") or [])
    return BidirectionalInfraPipeline.from_pipeline_steps(steps, handlers=handlers)


def bidirectional_pipeline_for_infra(
    infra: ResolvedInfra,
    *,
    handlers: dict[str, Any] | None = None,
) -> BidirectionalInfraPipeline:
    """Convenience wrapper for :func:`bidirectional_pipeline_for`."""
    return bidirectional_pipeline_for(infra.llm_proxy, handlers=handlers)


def _load_runtime_ref(ref: str, *, anchor: Path, workspace: WorkspaceConfig) -> InfraManifest:
    path = _resolve_runtime_ref_path(ref, anchor=anchor, workspace=workspace)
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


def _resolve_ref_path(ref: str, *, anchor: Path, workspace: WorkspaceConfig) -> Path:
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
        search_dirs=_infra_search_dirs(anchor, workspace),
    )


def _resolve_runtime_ref_path(ref: str, *, anchor: Path, workspace: WorkspaceConfig) -> Path:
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

    anchored = anchor / candidate
    if anchored.is_file():
        return anchored.resolve()

    return resolve_ref_with_search(
        ref,
        anchor,
        search_dirs=_runtime_search_dirs(anchor, workspace),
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


_RUNTIME_ENGINE_SPEC_KEYS = frozenset({"engine", "cache", "stream", "parallel"})
_RUNTIME_ENGINE_CACHE_KEYS = frozenset({"enabled", "read", "write"})
_RUNTIME_ENGINE_ENGINE_KEYS = frozenset(
    {"queue_depth", "max_auto_steps", "timeout", "enforce_tool_timeouts", "tool_worker", "tool_concurrency"}
)


def _validate_runtime_engine_spec(spec: dict[str, Any]) -> None:
    for key in spec:
        if key not in _RUNTIME_ENGINE_SPEC_KEYS:
            raise ValueError(f"RuntimeEngine spec: unknown field {key!r}")
    engine = spec.get("engine")
    if engine is not None:
        if not isinstance(engine, dict):
            raise ValueError("RuntimeEngine spec.engine must be an object")
        for key in engine:
            if key not in _RUNTIME_ENGINE_ENGINE_KEYS:
                raise ValueError(f"RuntimeEngine spec.engine: unknown field {key!r}")
        timeout = engine.get("timeout")
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout < 0):
            raise ValueError(f"RuntimeEngine spec.engine.timeout must be a number >= 0 or null, got {timeout!r}")
        if "enforce_tool_timeouts" in engine and not isinstance(engine["enforce_tool_timeouts"], bool):
            raise ValueError("RuntimeEngine spec.engine.enforce_tool_timeouts must be true or false")
        from mas.runtime.engine.tool_workers import ToolPlacement

        ToolPlacement(
            worker=str(engine.get("tool_worker", "thread")),
            concurrency=engine.get("tool_concurrency"),
        )  # validates the pair at load, not at the first tool call
    for block, allowed in (("cache", _RUNTIME_ENGINE_CACHE_KEYS),):
        raw = spec.get(block)
        if raw is None:
            continue
        if not isinstance(raw, dict):
            raise ValueError(f"RuntimeEngine spec.{block} must be an object")
        for key in raw:
            if key not in allowed:
                raise ValueError(f"RuntimeEngine spec.{block}: unknown field {key!r}")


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
                wraps_ids = tuple(
                    as_str_list(
                        read_aliased_field(
                            entry,
                            "wraps",
                            "applies_to",
                            where=f"{path}#{entry.get('id') or 'entry'}",
                        )
                    )
                )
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
            bundle_steps = read_aliased_field(
                spec,
                "pipeline",
                "interceptors",
                where=str(path),
            )
            for entry in bundle_steps or []:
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
        _validate_runtime_engine_spec(spec if isinstance(spec, dict) else {})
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
                steps.append(stamp_middleware_step(item, where=where))
        return InfraManifest(name=where, kind=kind, pipeline=steps, raw=data, stacks={where: list(steps)})

    if kind in {"InfraMiddleware", "InfraInterceptor"}:
        spec = data.get("spec") or {}
        params = _resolve_pipeline_param_paths(dict(spec.get("params") or {}), anchor=path.parent)
        step = {
            "layer": spec.get("layer") or spec.get("middleware") or path.stem.replace("-", "_"),
            "params": params,
        }
        for key in ("id", "enabled", "priority"):
            if key in spec:
                step[key] = spec[key]
        if "for" in spec:
            step["for"] = spec["for"]
        if "applies_to" in spec:
            step["applies_to"] = spec["applies_to"]
        if "per" in spec:
            step["per"] = spec["per"]
        return InfraManifest(
            name=str((data.get("metadata") or {}).get("name", path.stem)),
            kind=kind,
            pipeline=[stamp_middleware_step(step, where=str(path))],
            raw=data,
        )

    return InfraManifest.from_document(data)


def _merge(a: InfraManifest, b: InfraManifest) -> InfraManifest:
    return _merge_many([a, b])


def _connection_leaves(m: InfraManifest) -> dict[str, dict[str, Any]]:
    """LLMProxy / LLMLocal leaves that declare an endpoint (not policy overlays)."""
    if m.providers:
        return {
            str(name).strip(): dict(leaf)
            for name, leaf in m.providers.items()
            if str(name).strip() and str((leaf or {}).get("api_base") or "").strip()
        }
    if m.kind in _PROVIDER_KINDS and m.proxy.api_base:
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
    providers: dict[str, dict[str, Any]] = {}
    stacks: dict[str, list[dict[str, Any]]] = {}
    identities: dict[str, dict[str, Any]] = {}
    sandboxes: dict[str, dict[str, Any]] = {}
    authorizations: dict[str, dict[str, Any]] = {}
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
        applications.update(m.applications)
        identities.update(m.identities)
        sandboxes.update(m.sandboxes)
        authorizations.update(m.authorizations)
        if m.kind in {"Identity", "Sandbox", "Authorization"}:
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
            generation=generation,
        ),
        model_access=model_access,
        protocol=protocol,
        pipeline=pipeline,
        runtime_engine=runtime_engine,
        tool_servers=[tool_servers_by_id[sid] for sid in tool_server_order],
        applications=applications,
        providers=providers,
        stacks=stacks,
        identities=identities,
        sandboxes=sandboxes,
        authorizations=authorizations,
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
            return stamp_middleware_step(step, where=str(child_path))
        return stamp_middleware_step(
            {"layer": entry.split(":")[-1].replace("-", "_"), "params": {}},
            where=str(entry),
        )
    if isinstance(entry, dict):
        if "ref" in entry:
            return _resolve_pipeline_entry(str(entry["ref"]), anchor=anchor, workspace=workspace)
        mid = entry.get("layer") or entry.get("middleware") or entry.get("id")
        params = _resolve_pipeline_param_paths(dict(entry.get("params") or {}), anchor=anchor)
        step: dict[str, Any] = {"params": params}
        if entry.get("layer"):
            step["layer"] = entry.get("layer")
        elif entry.get("middleware"):
            step["middleware"] = entry.get("middleware")
        elif mid:
            step["layer"] = mid
        for key in ("id", "enabled", "for", "per", "applies_to", "priority"):
            if key in entry:
                step[key] = entry[key]
        return stamp_middleware_step(step, where=str(mid or "pipeline"))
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
    from mas.runtime.engine.infra_pipeline import (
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
    from mas.runtime.engine.infra_pipeline import is_cache_middleware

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
