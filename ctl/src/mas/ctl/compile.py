#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Compile a manifest + overlay stack into the resolved in-memory spec.

``mas-ctl compose`` emits EffectiveBind + placement. This module dumps the
author-facing Agent / MAS YAML after overlay merge, ``--control`` / ``--flavour``
attach, and runtime default
resolution — the dict ``chat`` / ``run-mas`` actually hold before bootstrap
wiring (delegation tools, skill injection, filesystem tool-ref expansion).
Control observability and governance stay on the Control; they are not copied
onto the compiled agent.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import yaml
from mas.ctl.compile_refs import rebase_file_refs, settle_overlay_tool_refs, tag_overlay_tool_refs
from mas.ctl.compile_settings import governance_items, kernel_settings, render_settings
from mas.ctl.infra import by_name
from mas.ctl.infra.identities import agency_row_id, declared_entry_id
from mas.ctl.manifest.agency_groups import AgencyGroupError, expand_agency_groups
from mas.ctl.manifest.mas_agent_merge import MasIndex, apply_loaded_agent_patch, index_mas
from mas.ctl.overlay import accumulate_agent_patches, loaded_agent_patches, merge_overlay, rekey_agent_patches
from mas.ctl.overlay.normalize import normalize_overlay
from mas.ctl.overrides import apply_root_overrides, overlay_for_session_agent, overrides_for_root
from mas.ctl.session.flavour_control import (
    ControlError,
    apply_control_overlays,
    apply_flavour_controls,
    apply_resolved_controls,
    is_control_document,
    refuse_control_overlays,
)
from mas.ctl.session.manifest_config import agent_id_from_manifest
from mas.ctl.validate import validate_data, validate_file, validation_enabled
from mas.ctl.workspace.config import WorkspaceConfig
from mas.runtime.agent_defaults import (
    agent_defaults,
    default_assembler_id,
    default_pattern_plugin_id,
)
from mas.runtime.secrets import load_checked_document
from mas.runtime.spec.model_ref import ANY_MODEL
from mas.runtime.spec.plugin_binding import normalize_plugin_binding, plugin_binding_id
from mas.runtime.spec.source import resolve_yaml_path

logger = logging.getLogger(__name__)

ResolvedLayout = Literal["tree", "bundle"]

_YAML_SUFFIXES = {".yaml", ".yml"}
_MAS_KINDS = {"mas", "app", "workflow"}
_SKIP_OVERLAY_KINDS = {"flavour", "infra"}
# Overrides of these session nodes are applied where the infra, Flavour and workspace are resolved.
_ROOTS_APPLIED_ELSEWHERE = frozenset({"infra", "flavour", "workspace"})


class CompileError(ValueError):
    """Manifest compile failed (kind, overlay target, or layout mismatch)."""


@dataclass
class CompiledManifest:
    """Compiled document; Agent/MAS additionally resolve overlays and defaults."""

    kind: str
    source: Path
    overlay_paths: list[Path]
    agent: dict[str, Any] | None = None
    mas: dict[str, Any] | None = None
    agents: dict[str, dict[str, Any]] = field(default_factory=dict)
    agent_ids: list[str] = field(default_factory=list)
    agent_relpaths: dict[str, str] = field(default_factory=dict)
    # the folder each agent file was read from: its relative file refs mean something only there
    agent_dirs: dict[str, Path] = field(default_factory=dict)
    # per agent: the run-time settings the file does not carry, under the spec that owns each (compile_settings)
    settings: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    # the merged RuntimeEngine settings (``engine:``) of the infra the compile resolved; ``verify`` reads its own here
    runtime_engine: dict[str, Any] = field(default_factory=dict)
    # the rows a Flavour's bind.identity / bind.authorize (by name) expands to, in words (infra.by_name)
    identity_lines: list[str] = field(default_factory=list)
    document: dict[str, Any] | None = None
    # advice that never fails the compile: a layer works without something it recommends (see chain_advice)
    advice: list[str] = field(default_factory=list)
    # per agent bound to a harness: its Application endpoint, the loop, and the Agent fields applied or not
    harness_lines: list[str] = field(default_factory=list)
    # one line per agency member: where its logic comes from (Agent spec, or an infra Application row)
    member_lines: list[str] = field(default_factory=list)


def fill_agent_defaults(
    doc: dict[str, Any],
    *,
    manifest_dir: Path | None = None,
    resolved_infra: Any = None,
    app_root: Path | None = None,
) -> dict[str, Any]:
    """Fill omitted agent spec fields with the same defaults the runtime uses.

    ``resolved_infra`` is the infra the run binds: its local tool source names the skills and tools folders, resolved
    against the agent's folder (``manifest_dir``, else ``app_root``) exactly as a session does."""
    out = copy.deepcopy(doc)
    out.pop("_validation_base_dir", None)
    if str(out.get("kind", "")).lower() != "agent":
        return out
    spec = out.setdefault("spec", {})
    if "context_plugin" in spec:
        raise CompileError("spec.context_plugin was removed; use spec.assembler")
    defaults = agent_defaults()

    dp = normalize_plugin_binding(spec.get("design_pattern"), field="spec.design_pattern")
    if not plugin_binding_id(dp, field="spec.design_pattern"):
        spec["design_pattern"] = copy.deepcopy(defaults["design_pattern"])
        dp = spec["design_pattern"]
    else:
        spec["design_pattern"] = dp
        if not (dp.get("type") or dp.get("ref")):
            dp["type"] = default_pattern_plugin_id()
    dp_params = dp.get("params")
    if not isinstance(dp_params, dict):
        dp_params = {}
        dp["params"] = dp_params
    from mas.runtime.kernel.config import KernelConfig

    kernel_defaults = KernelConfig()
    if kernel_defaults.max_auto_steps is not None:
        dp_params.setdefault("max_steps", kernel_defaults.max_auto_steps)
    dp_params.setdefault("max_cot_pass", kernel_defaults.max_cot_pass)
    dp_params.setdefault("parallel", kernel_defaults.parallel_tool_calls)

    _fill_models(spec)
    _fill_model_limits(spec, resolved_infra)
    _fill_memory(out, resolved_infra)

    from mas.library.standard.lib.context.compaction import apply_working_memory_compaction
    from mas.library.standard.lib.context.history_budget import fill_context_manager_defaults

    apply_working_memory_compaction(spec)
    fill_context_manager_defaults(spec)

    asm = normalize_plugin_binding(spec.get("assembler"), field="spec.assembler")
    if not plugin_binding_id(asm, field="spec.assembler"):
        spec["assembler"] = {"type": default_assembler_id()}
        asm = spec["assembler"]
    else:
        spec["assembler"] = asm
        if not (asm.get("type") or asm.get("ref")):
            asm["type"] = default_assembler_id()
    asm_params = asm.get("params")
    if not isinstance(asm_params, dict):
        asm_params = {}
        asm["params"] = asm_params
    asm_params.setdefault("emit_segments", True)
    asm_params.setdefault("always_reassemble", False)

    from mas.ctl.session.receive_api import fill_receive_binding, raw_binding

    communication = spec.get("communication")
    if not isinstance(communication, dict):
        communication = spec["communication"] = {}
    communication["receive_api"] = fill_receive_binding(raw_binding(spec))

    from mas.ctl.session.bootstrap import resolve_run_dirs
    from mas.ctl.session.default_system_plugins import fill_system_plugins

    dirs = resolve_run_dirs(out, resolved_infra, manifest_dir or app_root or Path.cwd())
    fill_system_plugins(out, skills_dir=dirs.skills_dir, auto_inject_scripts=dirs.skill_cfg.auto_inject_scripts)

    return out


def _with_memory_bindings(infra: Any, flavour_spec: dict[str, Any] | None, agent_ids: list[str]) -> Any:
    """``infra`` with the memory rows the Flavour binds, so a compiled spec shows where each memory lives.

    The names an agent's own rows (``bind.agents.<id>.memory``) give are kept apart: ``_fill_memory`` checks them
    against the memories the agent ends up with, overlay patches included."""
    if infra is None or not flavour_spec:
        return infra
    from dataclasses import replace

    from mas.ctl.infra.bind import memory_bindings

    bind = flavour_spec.get("bind") or {}
    own = {}
    for aid in agent_ids:
        rows = (
            ((bind.get("agents") or {}).get(aid) or {}).get("memory") if isinstance(bind.get("agents"), dict) else None
        )
        if isinstance(rows, dict) and rows:
            own[aid] = tuple(rows)
    return replace(infra, agent_memory=memory_bindings(infra, bind, agent_ids), agent_memory_own=own)


def _fill_memory(doc: dict[str, Any], infra: Any) -> None:
    """Write, in each ``spec.memory`` entry, where that memory lives: the ``bind.memory`` row, else ``sqlite:``.

    A hand-written ``binding`` is kept. The entries are validated here, so a bad one fails at compile time."""
    spec = doc["spec"]
    if not spec.get("memory"):
        return
    from mas.library.standard.lib.memory.entries import parse_memory
    from mas.runtime.registry.memory_stores import DEFAULT_URL
    from mas.runtime.secrets import SecretRef

    agent_id = agent_id_from_manifest(doc)
    rows = ((getattr(infra, "agent_memory", None) or {}).get(agent_id) or {}) if infra else {}
    entries = spec["memory"]
    declared = set(entries) if isinstance(entries, dict) else set()
    for name in ((getattr(infra, "agent_memory_own", None) or {}).get(agent_id) or ()) if infra else ():
        if name not in declared:
            raise CompileError(
                f"bind.agents.{agent_id}.memory.{name}: agent {agent_id!r} declares no memory {name!r} "
                f"(it has: {', '.join(sorted(declared)) or 'none'})"
            )
    if isinstance(entries, dict):
        for name, entry in entries.items():
            if isinstance(entry, dict) and "binding" not in entry:
                row = copy.deepcopy(rows.get(name) or {"url": DEFAULT_URL})
                if isinstance(row.get("secret"), SecretRef):  # the compiled spec holds no objects
                    row["secret"] = row["secret"].to_manifest()
                entry["binding"] = row
    try:
        parsed = parse_memory(spec, agent_id)
    except ValueError as exc:
        raise CompileError(f"Agent {agent_id!r}: {exc}") from None
    from mas.runtime.registry.memory_stores import memory_schemes, scheme_of

    try:
        served = memory_schemes()
    except ValueError as exc:
        raise CompileError(str(exc)) from None
    for name, entry in parsed.items():
        scheme = scheme_of(entry.binding.url)
        if scheme not in served:
            raise CompileError(
                f"Agent {agent_id!r}: memory {name!r} is at {entry.binding.url!r}, and no installed plugin serves "
                f"{scheme!r} (served: {', '.join(sorted(served)) or 'none'})"
            )


def _fill_model_limits(spec: dict[str, Any], infra: Any) -> None:
    """Write, in each model row that names a concrete model, the limits the run will resolve for it.

    A row key a user wrote is kept. The others are filled from the same sources the engine reads, in its order:
    the infra ``generation`` block, then the model catalog, then the defaults. ``context_window`` is written only
    when known (a catalog or infra value), never the 128,000-token guess; an output-token cap only when something
    sets one. A row with ``model: any`` is left alone: the model is chosen later. The environment is not read, so
    a file never carries a value from the shell that compiled it. Each row also gets ``model_data``: the prompt-cache
    facts and the cache-marker decision the run takes for that model, so they are read here and not searched for.
    """
    from mas.ctl.session.engine_factory import UnresolvedModelError, resolve_model_name
    from mas.library.standard.lib.llm.output_limits import resolve_output_limits

    generation = ((infra.llm_proxy if infra else {}) or {}).get("generation") or {}
    for row in spec.get("models") or []:
        if not isinstance(row, dict) or str(row.get("model") or "").strip() in ("", ANY_MODEL):
            continue
        try:
            name = resolve_model_name({"spec": {"models": [row]}}, infra)
        except (UnresolvedModelError, ValueError):  # no proxy or two proxies claim it: the run reports that
            continue
        limits = resolve_output_limits(
            {"spec": {"models": [{**row, "model": name}]}},
            model=name,
            generation=generation,
            env={},
            window_fallback=False,
        )
        known = {
            "context_window": limits.context_window,
            "max_tokens": limits.max_tokens,
            "max_completion_tokens": limits.max_completion_tokens,
        }
        for key, value in known.items():
            if value is not None:
                row.setdefault(key, value)
        from mas.ctl.manifest.sampling import resolve_sampling_param
        from mas.runtime.contracts.llm_provider import DEFAULT_TEMPERATURE

        row.setdefault(
            "temperature",
            # the whole spec, so a deprecated spec.llm.temperature still wins over the default, as at run time
            resolve_sampling_param(
                {"spec": {**spec, "models": [{**row, "model": name}]}}, "temperature", DEFAULT_TEMPERATURE, model=name
            ),
        )
        from mas.library.standard.lib.llm.model_data import cache_record

        row.setdefault("model_data", cache_record(name, row.get("prompt_cache_breakpoints")))
        policy = limits.truncation
        plain = (policy.factor, policy.max_tokens, policy.retries) == (2.0, None, 1)
        row.setdefault(
            "on_truncation",
            policy.action
            if plain
            else {
                "action": policy.action,
                "factor": policy.factor,
                "max_tokens": policy.max_tokens,
                "retries": policy.retries,
            },
        )


def _fill_models(spec: dict[str, Any]) -> None:
    """An omitted ``spec.models`` is one ``main`` row; a row without a model inherits (``any``)."""
    if not spec.get("models"):
        spec["models"] = [{"id": "main", "model": ANY_MODEL}]
        return
    for entry in spec["models"]:
        if isinstance(entry, dict) and not str(entry.get("model") or "").strip():
            entry["model"] = ANY_MODEL


def _kernel_settings(
    agent: dict[str, Any],
    control_rows: Sequence[dict[str, Any]],
    flavour_spec: dict[str, Any] | None,
    infra: Any,
    *,
    agent_id: str,
    entry_id: str,
    groups: dict[str, list[str]] | None = None,
) -> dict[str, dict[str, Any]]:
    """The run-time settings of one agent that no file of a compile carries (see ``compile_settings``)."""
    from mas.ctl.session.flavour_control.documents import resolve_controls

    rows = [*control_rows, *(resolve_controls(flavour_spec, search_dirs=()) if flavour_spec else [])]
    items = governance_items(
        agent.get("spec") or {}, control_rows=rows, agent_id=agent_id, entry_id=entry_id, groups=groups
    )
    return kernel_settings(items, getattr(infra, "runtime_engine", None))


def compile_manifest(
    manifest: Path,
    overlay_paths: list[Path] | None = None,
    *,
    overrides: tuple[str, ...] = (),
    fill_defaults: bool = True,
    validate: bool = True,
    workspace: Any = None,
    schema_kind: str | None = None,
    control_rows: Sequence[dict[str, Any]] = (),
    flavour_spec: dict[str, Any] | None = None,
    resolved_infra: Any = None,
    infra_refs: Sequence[str] = (),
    wire: bool = True,
) -> CompiledManifest:
    """Load ``manifest``, apply overlays, attach Controls, optionally fill runtime defaults.

    This is the one path from a manifest to the spec a run holds: ``mas-ctl compile`` dumps it, validation checks it
    and a run builds from the same pieces. Defaults are filled against the resolved infra (``resolved_infra``, else
    the workspace's and ``infra_refs``), so the skills and tools folders are the ones the run reads. ``wire=False``
    leaves out what the MAS derives for an agent (its next hops, its agency, tool names): the file then holds only
    what its author and the overlays wrote."""
    manifest = Path(manifest)
    overlays = [Path(p) for p in (overlay_paths or [])]
    doc = load_checked_document(manifest)
    kind = str(doc.get("kind") or "").strip()
    kind_l = kind.lower()
    if kind_l not in {"agent"} | _MAS_KINDS:
        from mas.ctl.overrides.apply import apply_manifest_overrides
        from mas.ctl.validate.schemas import declared_kind

        selected_schema = schema_kind or declared_kind(doc)
        if selected_schema is None:
            raise CompileError(f"compile requires a registered manifest schema, got {kind!r}")
        if overlays:
            raise CompileError("file overlays on non-Agent/MAS compile targets are not supported; use --override")
        if validate and validation_enabled():
            validate_data(doc, source=str(manifest), kind=selected_schema).raise_if_failed()
        result = apply_manifest_overrides(
            doc,
            overrides,
            validate=validate and validation_enabled(),
            schema_kind=selected_schema,
        )
        return CompiledManifest(
            kind=kind or selected_schema,
            source=manifest,
            overlay_paths=overlays,
            document=result,
        )

    if validate and validation_enabled():
        validate_file(manifest, kind="agent" if kind_l == "agent" else "mas").raise_if_failed()

    loaded = load_overlays(overlays, validate=validate)
    ws = workspace if workspace is not None else WorkspaceConfig.load(manifest.parent)
    refuse_control_overlays(overlays)
    attached_controls = list(control_rows)
    if flavour_spec:
        apply_control_overlays(flavour_spec, overlays)
    infra = resolved_infra
    if infra is None and fill_defaults:
        from mas.ctl.compose.runner import resolve_workspace_infra

        infra = resolve_workspace_infra(
            ws,
            anchor=manifest.parent,
            cli_refs=list(infra_refs),
            overrides=list(overrides_for_root(tuple(overrides), "infra")),
        )

    if kind_l == "agent":
        agent = merge_agent_overlays(doc, loaded, manifest.parent)
        if overrides:
            agent, _ = apply_overrides(agent, overrides, root="agent", validate=validate)
        infra = _with_memory_bindings(infra, flavour_spec, [agent_id_from_manifest(agent)])
        if fill_defaults:
            agent = fill_agent_defaults(
                agent, manifest_dir=manifest.parent, resolved_infra=infra, app_root=manifest.parent
            )
        try:
            aid = agent_id_from_manifest(agent)
            settings = (
                {aid: _kernel_settings(agent, attached_controls, flavour_spec, infra, agent_id=aid, entry_id=aid)}
                if fill_defaults
                else {}
            )
            agent = _attach_controls(
                agent,
                control_rows=attached_controls,
                flavour_spec=flavour_spec,
                agent_id=aid,
                entry_id=aid,
            )
        except ControlError as exc:
            raise CompileError(str(exc)) from exc
        if validate and validation_enabled():
            validate_data(agent, source=str(manifest), kind="agent", resolve_refs=False).raise_if_failed()
        return CompiledManifest(
            kind="Agent",
            source=manifest,
            overlay_paths=overlays,
            agent=_sanitize_doc(agent),
            agent_dirs={aid: manifest.parent},
            settings=settings,
            runtime_engine=dict(getattr(infra, "runtime_engine", None) or {}),
            harness_lines=_harness_lines([aid], infra, flavour_spec),
        )

    mas, agent_patches = merge_mas_overlays(doc, loaded, overrides, validate=validate)
    members = member_sources(mas, infra, flavour_spec)
    agents, agent_ids, relpaths, agent_dirs = _load_mas_agents(mas, mas_dir=manifest.parent)
    index = index_mas(mas)
    infra = _with_memory_bindings(infra, flavour_spec, list(agent_ids))
    for aid, adoc in list(agents.items()):
        agents[aid] = compile_agent(
            adoc,
            agent_id=aid,
            mas=mas,
            agent_patches=agent_patches,
            manifest_dir=agent_dirs[aid],
            resolved_infra=infra,
            app_root=manifest.parent,
            fill_defaults=fill_defaults,
            wire=wire,
            index=index,
        )

    entry = declared_entry_id(mas)
    groups = index.groups
    settings: dict[str, dict[str, dict[str, Any]]] = {}
    try:
        for aid in list(agent_ids):
            if fill_defaults:
                settings[aid] = _kernel_settings(
                    agents[aid], attached_controls, flavour_spec, infra, agent_id=aid, entry_id=entry, groups=groups
                )
            agents[aid] = _attach_controls(
                agents[aid],
                control_rows=attached_controls,
                flavour_spec=flavour_spec,
                agent_id=aid,
                entry_id=entry,
                groups=groups,
            )
    except ControlError as exc:
        raise CompileError(str(exc)) from exc
    agents = {aid: _sanitize_doc(adoc) for aid, adoc in agents.items()}
    try:
        identity_lines = by_name.explain_lines(
            by_name.plan((flavour_spec or {}).get("bind"), list(agent_ids), groups), list(agent_ids)
        )
    except by_name.ByNameError as exc:
        raise CompileError(str(exc)) from exc

    from mas.ctl.infra.bind import chain_advice

    return CompiledManifest(
        kind="MAS",
        source=manifest,
        overlay_paths=overlays,
        mas=_sanitize_doc(mas),
        agents=agents,
        agent_ids=agent_ids,
        agent_relpaths=relpaths,
        agent_dirs=agent_dirs,
        settings=settings,
        runtime_engine=dict(getattr(infra, "runtime_engine", None) or {}),
        identity_lines=identity_lines,
        advice=chain_advice(infra),
        harness_lines=_harness_lines(
            [*agent_ids, *(a for a, _l, k in members if k == "harness")],
            infra,
            flavour_spec,
            frozenset(a for a, _l, k in members if k == "harness"),
        ),
        member_lines=[line for _a, line, _k in members if line],
    )


def member_sources(mas: dict[str, Any], infra: Any, flavour_spec: dict[str, Any] | None) -> list[tuple[str, str, str]]:
    """Where each agency member comes from: ``(id, line, kind)``.

    ``kind`` is ``spec`` (``ref`` or an inline Agent: we host the logic), ``harness`` (``endpoint:`` and the Flavour
    binds a harness to the member: run behind our front by a2a-harness) or ``row`` (``endpoint:`` alone: someone else
    hosts it, called as it is). With no infra read, an ``endpoint:`` member is ``unchecked``. An ``endpoint:`` that
    names no Application row is a :class:`CompileError`.
    """
    from mas.ctl.harness.attach import bound_name

    out: list[tuple[str, str, str]] = []
    for entry in _agency_entries(mas):
        aid = agency_row_id(entry)
        ref = str(entry.get("ref") or "").strip()
        endpoint = str(entry.get("endpoint") or "").strip()
        harness = bound_name(aid, infra, flavour_spec)
        if _is_inline_agent(entry) or ref:
            how = f"run by harness {harness!r} (a2a-harness)" if harness else "run natively"
            out.append((aid, f"member {aid}: {'Agent spec ' + ref if ref else 'inline Agent spec'}, {how}", "spec"))
        elif infra is None:
            out.append((aid, "", "unchecked"))
        elif not isinstance(infra.applications.get(endpoint), dict):
            searched = ", ".join(str(r) for r in infra.refs) or "none"
            raise CompileError(
                f"agency entry {aid!r} has endpoint {endpoint!r}, but no infra Application row is named {endpoint!r} "
                f"(infra searched: {searched}). Either add an Application row {endpoint!r} (an agent that already "
                f"runs), or give the entry `ref: ./{aid}.yaml` (an Agent spec, run natively)"
            )
        elif harness:
            line = (
                f"member {aid}: endpoint, Application row {endpoint!r} (attached), "
                f"run behind our front by a2a-harness on {harness!r}"
            )
            out.append((aid, line, "harness"))
        else:
            out.append((aid, f"member {aid}: endpoint, Application row {endpoint!r}, called as it is", "row"))
    return out


def _harness_lines(
    agent_ids: list[str], infra: Any, flavour_spec: dict[str, Any] | None, external: frozenset[str] = frozenset()
) -> list[str]:
    from mas.ctl.harness import HarnessError
    from mas.ctl.harness.attach import compile_lines

    try:
        return compile_lines(agent_ids, infra, flavour_spec, external)
    except HarnessError as exc:
        raise CompileError(str(exc)) from exc


def merge_agent_overlays(
    agent: dict[str, Any], loaded: Sequence[tuple[Path, dict[str, Any]]], agent_dir: Path | None = None
) -> dict[str, Any]:
    """Merge the loaded overlays of an Agent document, refusing a MAS overlay or one aimed at another agent.

    ``agent_dir`` is the folder the agent is read from: a tool ref an overlay adds, written relative to the overlay,
    is rewritten to reach its file from there."""
    for ov_path, overlay in loaded:
        if _overlay_target_kind(overlay) in _MAS_KINDS:
            raise CompileError(f"cannot apply MAS overlay(s) to an Agent manifest: {ov_path.name}")
        _check_agent_overlay_name(overlay, ov_path, agent)
        agent = merge_overlay(agent, overlay)
    return settle_overlay_tool_refs(agent, agent_dir)


def merge_mas_overlays(
    mas: dict[str, Any],
    loaded: Sequence[tuple[Path, dict[str, Any]]],
    overrides: Sequence[str] = (),
    *,
    validate: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge overlays and session overrides into a MAS, expand its groups.

    Returns the MAS and the per-agent patches (keyed by concrete agent id) the overlays and overrides carry; apply
    them to a loaded agent with :func:`compile_agent`. A run and a compile both build the MAS here."""
    agent_patches: dict[str, dict] = {}
    for _ov_path, overlay in loaded:
        mas = merge_overlay(mas, overlay)
        agent_patches = accumulate_agent_patches(agent_patches, loaded_agent_patches(overlay, mas))
    if overrides:
        mas, cli_agent_patches = apply_overrides(mas, tuple(overrides), root="mas", validate=validate)
        agent_patches = accumulate_agent_patches(agent_patches, cli_agent_patches)
    if validate and validation_enabled():
        validate_data(mas, source="merged MAS", kind="mas", resolve_refs=False).raise_if_failed()
    mas = _expand_groups(mas)
    agent_patches = rekey_agent_patches(agent_patches, mas)
    return mas, agent_patches


def compile_agent(
    agent: dict[str, Any],
    *,
    agent_id: str,
    mas: dict[str, Any] | None,
    agent_patches: dict[str, Any] | None,
    manifest_dir: Path,
    resolved_infra: Any = None,
    app_root: Path | None = None,
    fill_defaults: bool = True,
    wire: bool = True,
    index: MasIndex | None = None,
) -> dict[str, Any]:
    """A MAS agent as the session builds it, the loaded document changed in place: the MAS's patches for this agent,
    its next hops from the MAS ``workflow``, filesystem tool refs, then the defaults against the
    bound infra. ``wire=False`` stops after the MAS's patches for this agent: no next hops or tool names. *index* is
    the MAS read once (:func:`index_mas`); a compile of many agents passes it so none of them scans the MAS again."""
    agent = apply_loaded_agent_patch(agent, agent_id=agent_id, agent_patches=agent_patches, mas_config=mas, index=index)
    agent = settle_overlay_tool_refs(agent, manifest_dir)
    if not wire:
        return agent
    mas_spec = (mas.get("spec") if isinstance(mas.get("spec"), dict) else mas) if isinstance(mas, dict) else {}
    # The runtime reads an agent's own next hops (`spec.communication.peers`), not the MAS workflow, so a design
    # pattern that sends (deterministic_parallel, ...) finds its peers.
    if isinstance(mas_spec.get("workflow"), dict):
        from mas.ctl.manifest.mas_agent_merge import compile_agent_spec

        compile_agent_spec(agent, mas_spec["workflow"], agent_id=agent_id, mas=mas, index=index)
    _inherit_mas_model(agent, mas_spec)
    from mas.runtime.spec.tool_refs import resolve_manifest_tool_refs

    agent = resolve_manifest_tool_refs(agent, manifest_dir)
    if not fill_defaults:
        return agent
    return fill_agent_defaults(
        agent, manifest_dir=manifest_dir, resolved_infra=resolved_infra, app_root=app_root or manifest_dir
    )


def _inherit_mas_model(agent: dict[str, Any], mas_spec: dict[str, Any]) -> None:
    """An agent whose model is omitted or ``any`` runs with the MAS's model, so the compiled agent names it.

    The CLI ``--model``, an experiment and the infra defaults rank around this step at run time and are not known
    here; a model they set still wins."""
    from mas.runtime.spec.model_ref import concrete_model, primary_model_binding, primary_model_string

    inherited = primary_model_string(mas_spec)
    if not inherited:
        return
    spec = agent.setdefault("spec", {})
    if concrete_model(primary_model_binding(agent).get("model")):
        return
    rows = spec.get("models")
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        row = primary_model_binding(agent) or rows[0]
        row["model"] = inherited
    else:
        spec["models"] = [{"id": "main", "model": inherited}]


def apply_overrides(
    document: dict[str, Any], overrides: tuple[str, ...], *, root: str, validate: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply session-tree assignments in CLI order; returns the document and the per-agent patches of a MAS."""
    from mas.runtime.spec.path_parser import parse_override

    result = document
    extra: dict[str, Any] = {}
    if not (document.get("spec") or {}).get("models"):
        paths = (parse_override(source).path for source in overrides)
        if any(
            p.root == root and p.parent is None and len(p.segments) > 1 and p.segments[1].name == "models"
            for p in paths
        ):
            # The row an omitted spec.models stands for (model: any inherits).
            result = copy.deepcopy(document)
            _fill_models(result.setdefault("spec", {}))
    for source in overrides:
        path = parse_override(source).path
        if path.root in _ROOTS_APPLIED_ELSEWHERE:
            continue
        if path.root == "manifest":
            raise CompileError(f"override root 'manifest' is not a session node; this file is {root!r} — use .{root}.…")
        if root == "mas" and path.root == "agent" and path.parent == "mas":
            overlay = overlay_for_session_agent(source)
            result = merge_overlay(result, overlay)
            extra = accumulate_agent_patches(extra, loaded_agent_patches(overlay, result))
            continue
        if root == "mas" and path.root == "agent":
            raise CompileError(
                f"{source!r} addresses a standalone agent; this document is a MAS. Use .mas.agent[id].spec…"
            )
        if root == "agent" and path.parent == "mas":
            raise CompileError(
                f"{source!r} addresses an agent under a MAS; this document is a standalone agent. Use .agent.spec…"
            )
        if path.root == root and path.parent is None:
            result = apply_root_overrides(result, (source,), root=root)
        else:
            raise CompileError(f"compile override {path.text} is not valid for this document; use .{root}.…")
    return result, extra


def resolve_layout(output: Path | None, layout: str) -> ResolvedLayout:
    """Pick tree vs bundle from ``--layout`` and the output path shape."""
    layout_l = layout.lower()
    if layout_l not in {"auto", "tree", "bundle"}:
        raise CompileError(f"unknown layout {layout!r}")
    if layout_l == "tree":
        if output is None:
            raise CompileError("--layout tree requires --output <directory>")
        if output.suffix.lower() in _YAML_SUFFIXES:
            raise CompileError("--layout tree writes a directory, not a YAML file")
        return "tree"
    if layout_l == "bundle":
        return "bundle"
    if output is None or output.suffix.lower() in _YAML_SUFFIXES:
        return "bundle"
    return "tree"


def _rebased(compiled: CompiledManifest, layout: ResolvedLayout, dest: Path | None) -> CompiledManifest:
    """The compiled manifest with each relative file ref rewritten to reach its file from where the output goes.

    ``dest`` is the output folder (tree) or file (bundle, Agent); ``None`` is stdout, read from the current folder."""
    if layout == "tree" and dest is not None:
        folder = dest
    elif dest is not None and dest.suffix.lower() in _YAML_SUFFIXES:
        folder = dest.parent
    else:
        folder = dest if dest is not None else Path.cwd()
    if compiled.kind == "Agent":
        if compiled.agent is None:
            return compiled
        source_dir = next(iter(compiled.agent_dirs.values()), compiled.source.parent)
        return replace(compiled, agent=rebase_file_refs(compiled.agent, source_dir, folder))
    if compiled.mas is None:
        return compiled
    agents = {}
    for aid, doc in compiled.agents.items():
        where = folder
        if layout == "tree":
            rel = compiled.agent_relpaths.get(aid) or f"agents/{aid}.yaml"
            where = (folder / Path(rel).parent) if ".." not in Path(rel).parts else folder / "agents"
        agents[aid] = rebase_file_refs(doc, compiled.agent_dirs.get(aid, compiled.source.parent), where)
    return replace(compiled, agents=agents)


def compiled_documents(
    compiled: CompiledManifest, layout: ResolvedLayout, dest: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Map relative output paths to YAML documents for the chosen layout.

    ``dest`` is where the output goes (see ``_rebased``): the documents' file refs reach their files from there."""
    if compiled.document is not None:
        return {compiled.source.name: copy.deepcopy(compiled.document)}
    compiled = _rebased(compiled, layout, dest)
    if compiled.kind == "Agent":
        if compiled.agent is None:
            raise CompileError("compiled Agent is missing agent document")
        name = compiled.source.name if compiled.source.suffix.lower() in _YAML_SUFFIXES else "agent.yaml"
        return {name: compiled.agent}
    if compiled.mas is None:
        raise CompileError("compiled MAS is missing mas document")
    if layout == "bundle":
        return {"mas.yaml": as_bundle_document(compiled)}
    docs: dict[str, dict[str, Any]] = {"mas.yaml": as_tree_mas(compiled)}
    for aid in compiled.agent_ids:
        rel = compiled.agent_relpaths.get(aid) or f"agents/{aid}.yaml"
        docs[rel] = compiled.agents[aid]
    return docs


def as_bundle_document(compiled: CompiledManifest) -> dict[str, Any]:
    """Single YAML document: Agent as-is, or MAS with agents inlined."""
    if compiled.kind == "Agent":
        if compiled.agent is None:
            raise CompileError("compiled Agent is missing agent document")
        return copy.deepcopy(compiled.agent)
    if compiled.mas is None:
        raise CompileError("compiled MAS is missing mas document")
    mas = copy.deepcopy(compiled.mas)
    spec = mas.setdefault("spec", {})
    agency = spec.setdefault("agency", {})
    inlined: list[dict[str, Any]] = []
    for aid in compiled.agent_ids:
        agent = copy.deepcopy(compiled.agents[aid])
        meta = agent.setdefault("metadata", {})
        if not meta.get("name"):
            meta["name"] = aid
        inlined.append(agent)
    agency["agents"] = inlined
    return mas


def as_tree_mas(compiled: CompiledManifest) -> dict[str, Any]:
    """MAS document with agency entries reduced to ``{id, ref}`` for a folder dump."""
    if compiled.mas is None:
        raise CompileError("compiled MAS is missing mas document")
    mas = copy.deepcopy(compiled.mas)
    spec = mas.setdefault("spec", {})
    agency = spec.setdefault("agency", {})
    agency["agents"] = [
        {"id": aid, "ref": compiled.agent_relpaths.get(aid) or f"agents/{aid}.yaml"} for aid in compiled.agent_ids
    ]
    return mas


def dump_yaml(doc: dict[str, Any]) -> str:
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def render_header(compiled: CompiledManifest) -> str:
    lines = [
        "# Generated by mas-ctl compile — overlays applied, runtime defaults resolved.",
        f"# Source: {compiled.source}",
    ]
    if compiled.overlay_paths:
        overlay_list = ", ".join(str(p) for p in compiled.overlay_paths)
        lines.append(f"# Overlays: {overlay_list}")
    lines.extend(compiled.identity_lines)
    lines.extend(f"# advice: {line}" for line in compiled.advice)
    lines.extend(f"# {line}" for line in [*compiled.member_lines, *compiled.harness_lines])
    lines.extend(compiled.identity_lines)
    lines.extend(render_settings(compiled.settings))
    return "\n".join(lines) + "\n"


def write_compiled(
    compiled: CompiledManifest,
    *,
    output: Path | None,
    layout: ResolvedLayout,
    header: bool = True,
) -> list[Path]:
    """Write compiled YAML. ``output is None`` is a caller-handled stdout case."""
    if output is None:
        raise CompileError("write_compiled requires an output path")
    docs = compiled_documents(compiled, layout, output)
    prefix = render_header(compiled) if header else ""
    written: list[Path] = []

    if layout == "bundle":
        if output.suffix.lower() in _YAML_SUFFIXES:
            path = output
        else:
            output.mkdir(parents=True, exist_ok=True)
            path = output / next(iter(docs))
        path.parent.mkdir(parents=True, exist_ok=True)
        body = dump_yaml(next(iter(docs.values())))
        path.write_text(prefix + body, encoding="utf-8")
        written.append(path)
        return written

    output.mkdir(parents=True, exist_ok=True)
    root = output.resolve()
    for rel, doc in docs.items():
        path = output / rel
        if not path.resolve().is_relative_to(root):
            raise CompileError(f"refusing to write {rel!r} outside the output folder {output}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(prefix + dump_yaml(doc), encoding="utf-8")
        written.append(path)
    return written


def _attach_controls(
    agent: dict[str, Any],
    *,
    control_rows: Sequence[dict[str, Any]],
    flavour_spec: dict[str, Any] | None,
    agent_id: str,
    entry_id: str,
    groups: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Resolve matching Controls. Observability and governance stay on the Control."""
    agent = apply_resolved_controls(
        agent,
        control_rows,
        agent_id=agent_id,
        entry_id=entry_id,
        groups=groups,
    )
    if flavour_spec:
        agent = apply_flavour_controls(
            agent,
            flavour_spec,
            agent_id=agent_id,
            entry_id=entry_id,
            groups=groups,
        )
    return agent


def load_overlays(
    overlay_paths: Sequence[Path],
    *,
    validate: bool,
    load: Callable[[Path], dict[str, Any]] = load_checked_document,
) -> list[tuple[Path, dict[str, Any]]]:
    """Load the overlay files that patch an Agent or MAS, normalized and (with ``validate``) checked.

    A Control document is validated and left to the Control attach; a Flavour or Infra overlay is skipped (compile
    emits Agent/MAS specs only). ``load`` reads a file (a caller with a cache passes its own)."""
    loaded: list[tuple[Path, dict[str, Any]]] = []
    check = validate and validation_enabled()
    for ov_path in overlay_paths:
        raw = load(ov_path)
        if is_control_document(raw):
            if check:
                validate_data(raw, source=str(ov_path), kind="control").raise_if_failed()
            continue
        if check:
            validate_data(raw, source=str(ov_path), kind="overlay").raise_if_failed()
        overlay = normalize_overlay(raw, name=ov_path.stem)
        overlay = tag_overlay_tool_refs(overlay, ov_path.parent)
        target_kind = _overlay_target_kind(overlay)
        if target_kind in _MAS_KINDS or target_kind == "agent":
            loaded.append((ov_path, overlay))
        elif target_kind == "control":
            continue
        elif target_kind in _SKIP_OVERLAY_KINDS:
            logger.warning(
                "skipping %s overlay %s (compile emits Agent/MAS specs only)",
                target_kind,
                ov_path,
            )
        else:
            raise CompileError(f"overlay {ov_path} has unsupported target.kind {target_kind!r}; expected Agent or MAS")
    return loaded


def _overlay_target_kind(overlay: dict[str, Any]) -> str:
    return str((overlay.get("spec") or {}).get("target", {}).get("kind") or "").lower()


def _check_agent_overlay_name(overlay: dict[str, Any], ov_path: Path, agent: dict[str, Any]) -> None:
    name = (overlay.get("spec") or {}).get("target", {}).get("name")
    if not (isinstance(name, str) and name.strip()):
        return
    meta = agent.get("metadata") or {}
    agent_id = str(meta.get("name") or agent.get("id") or "agent")
    if name.strip() != agent_id:
        raise CompileError(f"overlay {ov_path.name} targets agent {name.strip()!r}, not {agent_id!r}")


def _is_inline_agent(entry: dict[str, Any]) -> bool:
    return str(entry.get("kind", "")).lower() == "agent" and isinstance(entry.get("spec"), dict)


def _looks_like_scheme_ref(ref: str) -> bool:
    scheme, sep, rest = ref.partition(":")
    return bool(sep and scheme and "/" not in scheme and "\\" not in scheme and rest)


def _agent_relpath(entry: dict[str, Any], agent_id: str, *, group_member: bool = False) -> str:
    if group_member:  # the members of a group share one ref; each needs its own file
        return f"agents/{agent_id}.yaml"
    ref = entry.get("ref")
    if isinstance(ref, str) and ref.strip():
        raw = ref.strip()
        path = Path(raw)
        if not path.is_absolute() and not _looks_like_scheme_ref(raw) and ".." not in path.parts:
            return raw
    return f"agents/{agent_id}.yaml"


def _expand_groups(mas: dict[str, Any]) -> dict[str, Any]:
    try:
        return expand_agency_groups(mas)
    except AgencyGroupError as exc:
        raise CompileError(str(exc)) from exc


def _agency_entries(mas: dict[str, Any]) -> list[dict[str, Any]]:
    spec = mas.get("spec") or {}
    agency = spec.get("agency") or {}
    entries = list(agency.get("agents") or spec.get("agents") or [])
    return [e for e in entries if isinstance(e, dict)]


def _load_mas_agents(
    mas: dict[str, Any],
    *,
    mas_dir: Path,
) -> tuple[dict[str, dict[str, Any]], list[str], dict[str, str], dict[str, Path]]:
    """The agency's agents as loaded documents, with their ids, relative paths and folders (an inline agent's
    folder is the MAS's: the folder a run resolves its skills and tools against). A member with ``endpoint:`` has no
    document here."""
    agents: dict[str, dict[str, Any]] = {}
    agent_ids: list[str] = []
    relpaths: dict[str, str] = {}
    dirs: dict[str, Path] = {}
    paths: dict[str, Path] = {}  # the copies a count makes share one ref: it is resolved once
    for index, entry in enumerate(_agency_entries(mas)):
        aid = agency_row_id(entry) or f"agent-{index}"
        if aid in agents or entry.get("endpoint"):  # an endpoint member is hosted elsewhere: no document to load
            continue
        agent_dir = mas_dir
        if _is_inline_agent(entry):
            doc = copy.deepcopy(entry)
        else:
            ref = entry.get("ref")
            if not isinstance(ref, str) or not ref.strip():
                raise CompileError(f"agency agent {aid!r} is missing ref and is not an inline Agent")
            path = paths.get(ref.strip()) or paths.setdefault(ref.strip(), resolve_yaml_path(ref.strip(), mas_dir))
            doc = load_checked_document(path)
            agent_dir = path.parent
        agents[aid] = doc
        dirs[aid] = agent_dir
        agent_ids.append(aid)
        relpaths[aid] = _agent_relpath(entry, aid, group_member=bool(entry.get("group")))
    return agents, agent_ids, relpaths, dirs


def _sanitize_doc(doc: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out.pop("_validation_base_dir", None)
    return out
