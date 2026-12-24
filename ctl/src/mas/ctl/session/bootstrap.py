#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Runtime instantiation — ctl applies external state; runtime receives snapshots only."""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mas.ctl.adapters.checkpoint import (
    InMemoryCheckpointStore,
    JsonCheckpointStore,
    build_checkpoint_store,
)
from mas.ctl.adapters.memory_seed import (
    MemorySeed,
    MemorySeedLoader,
    seed_memories,
    seeds_from_manifest,
)
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.resolve import resolution_anchor
from mas.ctl.manifest.agency_groups import group_members
from mas.ctl.manifest.context_chunks import context_chunks_from_spec
from mas.ctl.session.engine_factory import EngineSelection, build_engine
from mas.ctl.validate import validate_file, validation_enabled
from mas.ctl.workspace.config import WorkspaceConfig
from mas.library.standard.plugins.checkpoint import (
    HybridCheckpointStore as LibraryHybridCheckpointStore,
)
from mas.library.standard.plugins.checkpoint import (
    InMemoryCheckpointStore as LibraryInMemoryCheckpointStore,
)
from mas.library.standard.plugins.checkpoint import (
    JsonCheckpointStore as LibraryJsonCheckpointStore,
)
from mas.runtime import settings
from mas.runtime.agent_defaults import default_pattern_plugin_id
from mas.runtime.contracts.context_host import new_context_host
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.spec.checkpoint import parse_checkpoint_policy
from mas.runtime.state.checkpoint_api import restore as restore_checkpoint
from mas.runtime.system_plugins.grants import is_control_tools_enabled, is_spawn_subagent_enabled, spawn_subagent_params
from mas.runtime.xdg import mas_state_root

if TYPE_CHECKING:
    from mas.library.standard.plugins.context.host import AutoCtxAssembler

logger = logging.getLogger(__name__)

_SKILL_TOOL_REFS = {
    "skills:tools/skill-access.tool.yaml",
    "pkg://skills/tools/skill-access.tool.yaml",
}
_SKILL_SHELL_REFS = {
    "skills:tools/run-skill-script.tool.yaml",
    "pkg://skills/tools/run-skill-script.tool.yaml",
}


def _supported_skill_impls() -> set[str]:
    """Discover accepted skill implementation names from PluginRegistry."""
    from mas.runtime.registry import get_registry

    return set(get_registry().list_names("skill_impl"))


def _overlay_providers_from_manifest(
    manifest: dict | None,
    resolved_infra: ResolvedInfra | None = None,
) -> list[Any]:
    """Instantiate providers from infra dependencies.

    MCP ``usage: connect`` servers are client providers; ``usage: listen`` entries
    are endpoints for the server command and are not connected here. An
    explicit local ToolServerRegistry claim re-adds the local provider beside MCP.
    """
    from mas.runtime.registry.tool_provider_registry import providers_from_manifest

    servers = (resolved_infra.tool_server_registry if resolved_infra else None) or {}
    return providers_from_manifest(manifest, tool_servers=servers)


@dataclass(frozen=True)
class _SkillPluginConfig:
    impl: str = "native"
    base_dir: Path | None = None
    auto_inject_scripts: bool = False
    pin_activated: bool = True
    allow_unload: bool = False
    auto_load: bool = False


@dataclass
class InstantiationOptions:
    pattern_plugin_id: str = field(default_factory=default_pattern_plugin_id)
    memory_seed_path: Path | None = None
    memory_seeds: list[MemorySeed] = field(default_factory=list)
    checkpoint_path: Path | None = None
    checkpoint_dir: Path | None = None
    validate_manifests: bool = True
    agent_manifest: dict | None = None
    manifest_dir: Path | None = None
    app_root: Path | None = None
    resolved_infra: ResolvedInfra | None = None
    workspace: WorkspaceConfig | None = None
    enable_observability: bool = True
    enable_governance: bool = True
    enable_coordination: bool = True
    hitl_contract: object | None = None
    user_io_contract: object | None = None
    cache_read_override: bool | None = None
    cache_write_override: bool | None = None
    cache_read_only: bool = False
    # A run folder whose recorded routing (the models its endpoints reported) this run follows: a replay.
    replay_run: Path | None = None
    stream_override: bool | None = None
    engine: Any | None = None
    runtime_refs_cli: tuple[str, ...] = ()
    events_file: str | None = None
    # The folder of a lab or benchmark run: what the run keeps beside its traces, such as the state of skill scripts.
    run_dir: Path | None = None
    model_override: str | None = None
    parent_default_model: str | None = None
    experiment_default_model: str | None = None
    experiment_model_slots: dict[str, str] | None = None
    parent_spec: dict | None = None
    flavour_spec: dict | None = None
    obs_binding_override: Any | None = None
    obs_from_cli: bool = False
    obs_config: Any | None = None
    obs_attach_plugins: bool = True
    entry_id: str | None = None
    media_store: Any = None


def hitl_contract_for_mode(mode: str) -> object | None:
    """``auto``: unattended run, answer HITL at once; ``block``: default registry wait."""
    if mode != "auto":
        return None
    from mas.runtime.registry import get_registry

    return get_registry().instantiate_by_type("hitl_contract", "auto_resolve")


def _infra_anchor(options: InstantiationOptions, ws: WorkspaceConfig) -> Path | None:
    """Anchor for infra refs; a resume with no manifest and no workspace root uses the checkpoint's directory."""
    if options.manifest_dir is not None or ws.root:
        return options.manifest_dir
    if options.checkpoint_path:
        return Path(options.checkpoint_path).expanduser().resolve().parent
    return None


def instantiate_runtime(
    options: InstantiationOptions,
    *,
    hitl=None,
) -> tuple[
    RuntimeInstance,
    JsonCheckpointStore | InMemoryCheckpointStore | LibraryHybridCheckpointStore | None,
]:
    """Ctl-owned bootstrap: validate seeds/checkpoints, build instance, restore state.

    The instance carries a ``conversation_factory`` that runs this bootstrap
    again on a pristine copy of ``options``: a new conversation gets its own
    kernel, context and engine, and starts without the checkpoint this one
    restored. An injected ``options.engine`` cannot be rebuilt, so no factory.
    """
    from mas.ctl.harness.attach import bound_name
    from mas.ctl.run_imports import import_for_spec

    if options.agent_manifest and options.resolved_infra is not None:
        from mas.ctl.session.manifest_config import agent_id_from_manifest

        agent_id = agent_id_from_manifest(options.agent_manifest)
        if bound_name(agent_id, options.resolved_infra) is not None:
            raise ValueError(
                f"Agent {agent_id!r} is bound to a harness (bind.agents.{agent_id}.harness), "
                "which only `mas-ctl serve` hosts; this entry point builds a kernel agent"
            )
    # Everything this agent names is imported here, on the starting thread, before the kernel's threads start.
    import_for_spec(options.agent_manifest, options.parent_spec, options.resolved_infra, options.flavour_spec)
    rebuild = _conversation_options(options)
    seeds: list[MemorySeed] = list(options.memory_seeds)
    if options.memory_seed_path:
        if options.validate_manifests and validation_enabled():
            validate_file(options.memory_seed_path, kind="memory_seed").raise_if_failed()
        seeds = [*seeds, *MemorySeedLoader.load_path(options.memory_seed_path)]
    if options.agent_manifest:
        seen = {s.key for s in seeds}
        for seed in seeds_from_manifest(options.agent_manifest):
            if seed.key not in seen:
                seeds.append(seed)
                seen.add(seed.key)

    ws = options.workspace or WorkspaceConfig.load(options.manifest_dir)
    if options.agent_manifest is not None:
        if options.flavour_spec:
            from mas.ctl.infra.identities import declared_entry_id
            from mas.ctl.session.flavour_control import apply_flavour_controls
            from mas.ctl.session.manifest_config import agent_id_from_manifest

            agent_id = agent_id_from_manifest(options.agent_manifest)
            parent = options.parent_spec
            if parent:
                entry = declared_entry_id(parent)
                groups = group_members(parent)
            else:
                entry = agent_id
                groups = None
            apply_flavour_controls(
                options.agent_manifest,
                options.flavour_spec,
                agent_id=agent_id,
                entry_id=entry,
                groups=groups,
            )
    policy = parse_checkpoint_policy(((options.agent_manifest or {}).get("spec") or {}).get("checkpoint"))
    store = build_checkpoint_store(policy, options.checkpoint_dir, validate=options.validate_manifests)
    if store is None and policy.resolved_storage() == "memory":
        store = InMemoryCheckpointStore()
    ctx = new_context_host(pattern_plugin_id=options.pattern_plugin_id)
    ctx.checkpoint_portability = policy.portability
    _bind_archive_artefact(ctx, options)
    # Resolve local resource paths relative to the app root, not the process CWD.
    skill_base = options.manifest_dir or options.app_root or Path.cwd()
    dirs = resolve_run_dirs(options.agent_manifest, options.resolved_infra, skill_base)
    local_source, tools_dir, skills_dir, skill_cfg = dirs.source, dirs.tools_dir, dirs.skills_dir, dirs.skill_cfg
    skills_state_dir = _resolve_skills_state_dir(local_source, skill_base, options.run_dir)
    _apply_manifest_context(
        ctx,
        options.agent_manifest,
        options.manifest_dir,
        app_root=options.app_root,
    )
    if options.agent_manifest and skill_base:
        from mas.library.skills.plugins.sk_catalog import attach_skill_catalog_plugin

        pulled = []
        libraries = options.resolved_infra.artifact_libraries if options.resolved_infra is not None else {}
        from agentskills import skill_refs_from_manifest
        from mas.library.skills.lib.remote import has_remote_skill_refs

        if libraries or has_remote_skill_refs(options.agent_manifest):
            from mas.ctl.library.pull import materialise_refs
            from mas.ctl.library.service import configs_from_infra, lock_workspace_root
            from mas.ctl.workspace.config import UserConfig

            configs = configs_from_infra(libraries)
            cache_dir = UserConfig.load().cache_dir
            if options.workspace is not None:
                workspace_root = lock_workspace_root(options.workspace)
            else:
                workspace_root = options.manifest_dir
            remote_refs = [
                str(ref).strip()
                for ref in skill_refs_from_manifest(options.agent_manifest)
                if str(ref).strip().startswith("@")
            ]
            pulled = materialise_refs(remote_refs, configs, cache_dir=cache_dir, workspace=workspace_root)
        attach_skill_catalog_plugin(
            ctx,
            options.agent_manifest,
            skill_cfg.base_dir or skill_base,
            impl=skill_cfg.impl,
            auto_load=skill_cfg.auto_load,
            pin_activated=skill_cfg.pin_activated,
            allow_unload=skill_cfg.allow_unload,
            pulled=pulled or None,
        )
        ctx.handles.skill_pin_activated = skill_cfg.pin_activated
        ctx.handles.skill_allow_unload = skill_cfg.allow_unload
    ctx.capture_baseline()
    spec = dict((options.agent_manifest or {}).get("spec") or {})
    if options.flavour_spec:
        from mas.ctl.infra.identities import declared_entry_id
        from mas.ctl.session.manifest_config import agent_id_from_manifest, spec_with_control_lists

        agent_id = agent_id_from_manifest(options.agent_manifest)
        parent = options.parent_spec
        groups = None
        if options.entry_id:
            entry = options.entry_id
            if parent:
                groups = group_members(parent)
        elif parent:
            entry = declared_entry_id(parent)
            groups = group_members(parent)
        else:
            entry = agent_id
        spec = spec_with_control_lists(
            spec,
            options.flavour_spec,
            agent_id=agent_id,
            entry_id=entry,
            groups=groups,
        )
    if options.resolved_infra is not None and options.resolved_infra.identity_scope:
        # the gate and the identity tools find this run's wallets under the token its layers hold
        spec = {**spec, "identity_scope": options.resolved_infra.identity_scope}
    spawn_params = spawn_subagent_params(spec)
    ctx.handles.allow_subagent_spawning = is_spawn_subagent_enabled(spec)
    ctx.handles.allow_control_tools = is_control_tools_enabled(spec)
    ctx.handles.subagent_templates = list((spawn_params or {}).get("templates") or [])
    # Pre-parse spec to derive kernel config once; pass to build_engine to avoid double-parsing.
    from mas.runtime.spec.parser import parse_agent_spec

    _runtime_engine = (
        dict(options.resolved_infra.runtime_engine)
        if options.resolved_infra and options.resolved_infra.runtime_engine
        else None
    )
    _kernel_cfg, _obs_binding = parse_agent_spec(
        spec,
        runtime_engine=_runtime_engine,
        manifest_dir=options.manifest_dir,
    )
    if options.engine is not None:
        selection = EngineSelection(
            engine=options.engine,
            mode="injected",
            reason="InstantiationOptions.engine",
        )
    else:
        from mas.ctl.session.manifest_config import agent_id_from_manifest

        if options.media_store is None:
            from mas.ctl.media import directory_store_for_events_file

            options = replace(options, media_store=directory_store_for_events_file(options.events_file))
        selection = build_engine(
            ctx,
            options.agent_manifest,
            options.resolved_infra,
            pattern_plugin_id=options.pattern_plugin_id,
            workspace_default_model=ws.default_model,
            anchor=resolution_anchor(_infra_anchor(options, ws), ws),
            workspace=ws,
            kernel_config=_kernel_cfg,
            cache_read_override=options.cache_read_override,
            cache_write_override=options.cache_write_override,
            cache_read_only=options.cache_read_only,
            replay_run=options.replay_run,
            stream_override=options.stream_override,
            runtime_refs_cli=list(options.runtime_refs_cli),
            model_override=options.model_override,
            parent_default_model=options.parent_default_model,
            experiment_default_model=options.experiment_default_model,
            flavour_spec=options.flavour_spec,
            agent_id=agent_id_from_manifest(options.agent_manifest),
            entry_id=str(options.entry_id or ""),
            media_store=options.media_store,
        )
    engine_obj = selection.engine
    if engine_obj is not None:
        engine_obj.model_slots = options.experiment_model_slots or {}
        engine_obj.parent_spec = options.parent_spec
    logger.debug("Engine mode=%s (%s)", selection.mode, selection.reason)

    from mas.library.standard.lib.context.compaction import apply_working_memory_compaction

    apply_working_memory_compaction(spec, engine=selection.engine)
    if "context_manager" in spec and options.agent_manifest is not None:
        # working_memory.compaction → context_manager is applied to a shallow
        # copy of spec; keep the engine's live manifest in sync. The engine
        # itself is bound onto ctx at driver init, not written into spec params.
        options.agent_manifest.setdefault("spec", {})["context_manager"] = spec["context_manager"]

    from mas.ctl.session.manifest_config import require_agent_id_from_manifest, resolve_mas_id

    agent_id = require_agent_id_from_manifest(options.agent_manifest)
    mas_id = resolve_mas_id(options.agent_manifest)
    instance = RuntimeInstance.from_spec(
        spec,
        base_dir=options.manifest_dir,
        agent_id=agent_id,
        mas_id=mas_id,
        hitl=hitl,
        engine=selection.engine,
        ctx=ctx,
        enable_observability=options.enable_observability,
        enable_governance=options.enable_governance,
        enable_coordination=options.enable_coordination,
        runtime_engine=_runtime_engine,
        obs_binding_override=options.obs_binding_override,
        obs_from_cli=options.obs_from_cli,
        attach_obs_plugins=options.obs_attach_plugins,
    )
    if options.resolved_infra is not None and options.resolved_infra.identity_scope:
        # the wallets this run's identity layers hold go into this session's checkpoints, now and as layers are built
        from mas.library.standard.lib.identity import holders

        holders.bind_state(options.resolved_infra.identity_scope, agent_id, instance.kernel.config.state)
    working_memory_spec = spec.get("working_memory")
    if isinstance(working_memory_spec, dict):
        from mas.runtime.contracts.context_host import WorkingMemoryConfig

        instance.working_memory = WorkingMemoryConfig(persistent=bool(working_memory_spec.get("persistent", True)))
    from mas.library.standard.lib.memory.entries import parse_memory

    try:
        memories = parse_memory(spec, agent_id)
    except ValueError as exc:
        raise ValueError(f"Agent {agent_id!r}: {exc}") from None
    if seeds:
        seed_memories(memories, seeds)
    if any(entry.context is not None for entry in memories.values()):
        from mas.library.standard.lib.context.plugin_collection import PluginCollection
        from mas.library.standard.lib.memory.context import MemoryContext
        from mas.library.standard.lib.memory.host import MemoryHost

        collection = getattr(ctx, "plugin_collection", None)
        if collection is None:
            ctx.plugin_collection = collection = PluginCollection()
        collection.register(MemoryContext(MemoryHost(memories)))

    if options.checkpoint_path:
        path = Path(options.checkpoint_path)
        if isinstance(store, (LibraryJsonCheckpointStore, LibraryHybridCheckpointStore)):
            reader = store
        elif isinstance(store, LibraryInMemoryCheckpointStore) and path in store.snapshots:
            reader = store
        else:
            reader = JsonCheckpointStore(path.parent)
        payload = restore_checkpoint(reader, path)
        instance.load_checkpoint(payload["kernel"])
        if policy.resolved_storage() == "memory":
            store = InMemoryCheckpointStore()
        else:
            store = reader

    instance.capture_session_baseline()
    ctx_obj = getattr(instance.driver, "ctx", None)
    if ctx_obj is not None and not str(getattr(ctx_obj, "agent_id", "") or ""):
        ctx_obj.agent_id = agent_id
    if not getattr(instance.driver, "agent_id", None):
        instance.driver.agent_id = agent_id
    _arm_transport_before_tools(options, instance, agent_id)
    # Attach tools even in CLI-only mode (manifest_dir may be None for --tool flags)
    if options.agent_manifest:
        from mas.runtime.registry.tool_servers import attach_manifest_tools_to_instance

        hitl_contract = _resolve_interface_contract(
            options.hitl_contract,
            options.agent_manifest,
            "hitl_contract",
        )
        user_io_contract = _resolve_interface_contract(
            options.user_io_contract,
            options.agent_manifest,
            "user_io_contract",
        )
        attach_manifest_tools_to_instance(
            instance,
            options.agent_manifest,
            options.manifest_dir or Path.cwd(),
            app_root=options.app_root or options.manifest_dir,
            workspace_root=ws.root if ws.found else None,
            agent_id=agent_id,
            bind_scope=options.resolved_infra.identity_scope if options.resolved_infra is not None else "",
            hitl_contract=hitl_contract,
            user_io_contract=user_io_contract,
            tools_dir=tools_dir,
            skills_dir=skills_dir,
            skills_state_dir=skills_state_dir,
            overlay_providers=_overlay_providers_from_manifest(
                options.agent_manifest,
                options.resolved_infra,
            ),
        )
    if options.agent_manifest and not options.parent_spec:
        from mas.ctl.manifest.mas_agent_merge import has_standalone_send_api, wire_entry_engine_delegation
        from mas.library.standard.plugins.agentcomm.local import LocalAgentComm

        if has_standalone_send_api(options.agent_manifest):
            # an agent served alone has no peers, but ``reply`` needs none; the server sets where it lands
            wire_entry_engine_delegation(
                instance.driver.engine,
                options.agent_manifest,
                options.manifest_dir or Path.cwd(),
                comm=LocalAgentComm(_no_peer_turn),
                entry_agent_id=agent_id,
                peers=[],
            )
    if rebuild is not None:

        def _new_conversation(
            _options: InstantiationOptions = rebuild,
            _hitl: Any = hitl,
            _parent: RuntimeInstance = instance,
            _agent_id: str = agent_id,
        ) -> RuntimeInstance:
            child, _ = instantiate_runtime(_conversation_options(_options), hitl=_hitl)
            _carry_run_inputs(_parent, child)
            plugin_set = _parent.obs_plugin_set
            if plugin_set is not None:
                from mas.runtime.driver.obs_sinks import attach_observability_plugin_set

                attach_observability_plugin_set(plugin_set, child, agent_id=_agent_id, begin_run=False)
            return child

        instance.conversation_factory = _new_conversation
    return instance, store


def _carry_run_inputs(parent: RuntimeInstance, child: RuntimeInstance) -> None:
    """A new conversation of an agent sees the run's dataset fixtures and overlay params, as its first one does.

    The host attaches them to the instances it built (``ctx.tool_fixtures``, ``ctx.runtime_params``) after bootstrap,
    so a conversation built later from ``options`` alone would start without them: a peer's message would then reach
    an agent whose fixture-backed tools fail. They are read when the conversation is built, never copied back.
    """
    parent_ctx = getattr(getattr(parent, "driver", None), "ctx", None)
    child_ctx = getattr(getattr(child, "driver", None), "ctx", None)
    if parent_ctx is None or child_ctx is None:
        return
    fixtures = getattr(parent_ctx, "tool_fixtures", None)
    if fixtures is not None and getattr(child_ctx, "tool_fixtures", None) is None:
        child_ctx.tool_fixtures = fixtures
    params = getattr(parent_ctx, "runtime_params", None)
    if params and not getattr(child_ctx, "runtime_params", None):
        child_ctx.runtime_params = dict(params)


async def _no_peer_turn(*_args: Any, **_kwargs: Any) -> str:
    raise RuntimeError("an agent served alone has no peers")


def _arm_transport_before_tools(
    options: InstantiationOptions,
    instance: "RuntimeInstance",
    agent_id: str,
) -> None:
    """Bind sinks and the process bus before MCP ``tools/list`` (and other protocol I/O)."""
    from mas.ctl.session.observability import _apply_transport, obs_config_to_binding, setup_instance_obs

    if not options.enable_observability:
        _apply_transport(None)
        return
    if options.obs_config is None:
        return
    if instance.obs_plugin_set is None and options.obs_attach_plugins:
        setup_instance_obs(
            instance,
            options.obs_config,
            base_dir=options.manifest_dir or Path.cwd(),
            agent_id=agent_id,
        )
        return
    _apply_transport(obs_config_to_binding(options.obs_config))
    plugin_set = instance.obs_plugin_set
    op = instance.driver.observability
    if plugin_set is not None and op is not None:
        plugin_set.begin_run(op)


def _conversation_options(options: InstantiationOptions) -> InstantiationOptions | None:
    """A copy of ``options`` that bootstrap may mutate, minus per-run restore state.

    ``None`` when an engine was injected: it is one object and cannot be rebuilt.
    """
    if options.engine is not None:
        return None
    return replace(
        options,
        agent_manifest=copy.deepcopy(options.agent_manifest),
        parent_spec=copy.deepcopy(options.parent_spec),
        flavour_spec=copy.deepcopy(options.flavour_spec),
        experiment_model_slots=dict(options.experiment_model_slots or {}) or None,
        checkpoint_path=None,
        checkpoint_dir=None,
        obs_attach_plugins=False,
    )


def resolve_archive_dir(options: InstantiationOptions) -> str:
    """On-disk archive directory, or empty.

    Persist is off unless ``mas_ctl.archive.enabled`` is true. A path, an
    events file, or a checkpoint directory never turns it on — scaled
    experiments must not fill the disk by accident. ``paths.archive_dir``
    only chooses the location after enable.
    """
    from mas.runtime.spec.schema_defaults_generated import ARCHIVE_DIR_NAME, ARCHIVE_ENABLED

    ws = options.workspace
    archive_cfg = ws.mas_ctl.get("archive") if ws is not None else {}
    if not isinstance(archive_cfg, dict):
        archive_cfg = {}
    if not archive_cfg.get("enabled", ARCHIVE_ENABLED):
        return ""
    explicit = str((ws.paths.get("archive_dir") if ws is not None else "") or "").strip()
    dir_name = str(archive_cfg.get("dir_name") or ARCHIVE_DIR_NAME)
    if explicit and Path(explicit).is_absolute():
        return explicit
    events_file = str(options.events_file or "").strip()
    if events_file:
        events_path = Path(events_file).expanduser()
        if not events_path.is_absolute():
            root = options.app_root or options.manifest_dir or Path.cwd()
            events_path = root / events_path
        folder = events_path.parent if events_path.suffix else events_path
        name = Path(explicit).name if explicit else dir_name
        return str(folder / name)
    if explicit:
        root = options.app_root or options.manifest_dir or Path.cwd()
        return str(root / explicit)
    return ""


def _bind_archive_artefact(ctx: AutoCtxAssembler, options: InstantiationOptions) -> None:
    """Archive path/watermark come from config.yaml / run home, never agent spec."""
    ws = options.workspace
    watermark = None
    if ws is not None:
        archive_cfg = ws.mas_ctl.get("archive")
        if isinstance(archive_cfg, dict) and archive_cfg.get("memory_watermark_bytes") is not None:
            watermark = int(archive_cfg["memory_watermark_bytes"])
    ctx.archive_dir = resolve_archive_dir(options)
    if ws is not None:
        archive_cfg = ws.mas_ctl.get("archive")
        cap = archive_cfg.get("max_bytes") if isinstance(archive_cfg, dict) else None
        if cap is not None:
            ctx.archive_max_bytes = cap
        on_overflow = archive_cfg.get("on_overflow") if isinstance(archive_cfg, dict) else None
        if on_overflow is not None:
            if on_overflow not in ("trim", "error"):
                raise ValueError(
                    f"config.yaml mas_ctl.archive.on_overflow must be 'trim' or 'error', not {on_overflow!r}"
                )
            ctx.archive_on_overflow = on_overflow
    if watermark is not None:
        ctx.archive_watermark_bytes = watermark
    if policy_needs_deep_fallback(ctx):
        ctx.checkpoint_portability = "self_contained"


def policy_needs_deep_fallback(ctx: AutoCtxAssembler) -> bool:
    """Shallow checkpoints require an on-disk archive."""
    return ctx.checkpoint_portability == "reference" and not ctx.archive_dir


def _resolve_interface_contract(explicit: object | None, manifest: dict | None, spec_key: str) -> object:
    """Resolve a manifest contract binding unless the caller supplied an instance."""
    if explicit is not None:
        return explicit
    from mas.runtime.registry import get_registry

    try:
        return get_registry().create(spec_key, manifest=manifest)
    except KeyError as exc:
        raise ValueError(f"unable to resolve spec.{spec_key}: {exc}") from exc


def _apply_manifest_context(
    ctx: AutoCtxAssembler,
    manifest: dict | None,
    manifest_dir: Path | None,
    *,
    app_root: Path | None = None,
) -> None:
    if not manifest:
        return
    spec = manifest.get("spec") or {}
    base = app_root or manifest_dir or Path.cwd()
    ctx.injected_context.extend(context_chunks_from_spec(spec, base_dir=base))


@dataclass(frozen=True)
class RunDirs:
    """The folders a run reads tools and skills from: the local tool source of the resolved infra, else the defaults."""

    source: dict[str, Any]
    tools_dir: Path
    skills_dir: Path
    skill_cfg: Any


def resolve_run_dirs(manifest: dict | None, resolved_infra: ResolvedInfra | None, base: Path) -> RunDirs:
    """Resolve the local tool source and the skill settings against ``base``.

    ``base`` is the folder of the agent file (or the app root). A run and ``mas-ctl compile`` both call this, so the
    spec compile shows names the folders the run reads."""
    tool_servers = (resolved_infra.tool_server_registry if resolved_infra else {}) or {}
    source = next(
        (server for server in tool_servers.values() if str(server.get("protocol") or "").lower() == "local"),
        {},
    )
    tools_dir = _resolve_local_resource_dir(source.get("tools_dir", "tools"), base)
    skills_dir = _resolve_local_resource_dir(source.get("skills_dir", "skills"), base)
    cfg = resolve_skill_plugin_config(manifest, default_base_dir=skills_dir, relative_base_dir=base)
    return RunDirs(source=source, tools_dir=tools_dir, skills_dir=cfg.base_dir or skills_dir, skill_cfg=cfg)


def _resolve_local_resource_dir(value: Any, app_root: Path) -> Path:
    path = Path(str(value or ".")).expanduser()
    return path.resolve() if path.is_absolute() else (app_root / path).resolve()


def _resolve_skills_state_dir(local_source: dict[str, Any], app_root: Path, run_dir: Path | None = None) -> Path:
    """``skills_state_dir`` of the local tool source, which needs no infra file to be set.

    Unset means ``skill-state`` inside the run's folder when the host gives one (a lab or benchmark run, so the state is
    kept with the run), and otherwise the XDG state root's ``skill-state``.
    """
    value = local_source.get("skills_state_dir")
    if value is None or str(value).strip() == "":
        if run_dir is not None:
            return (Path(run_dir).resolve() / "skill-state").resolve()
        return (mas_state_root() / "skill-state").resolve()
    return _resolve_local_resource_dir(value, app_root)


def resolve_skill_plugin_config(
    manifest: dict[str, Any] | None,
    *,
    default_base_dir: Path,
    relative_base_dir: Path | None = None,
) -> _SkillPluginConfig:
    """Resolve skill plugin implementation from overlay/manifest/env settings.

    Priority: the ``MAS_SKILL_IMPL`` setting (command-line override) > spec.context_sources (plugin list, same
    shape as observability) > legacy manifest tool/context declarations > default.
    """
    env_impl = settings.get("MAS_SKILL_IMPL").strip().lower()
    supported_impls = _supported_skill_impls()
    impl = "native"
    rel_base: str | None = None
    auto_inject_scripts = False
    pin_activated = True
    allow_unload = False
    auto_load = False

    spec = manifest.get("spec") if isinstance(manifest, dict) and isinstance(manifest.get("spec"), dict) else {}
    context_sources_raw = spec.get("context_sources") if isinstance(spec, dict) else None
    if context_sources_raw:
        from mas.runtime.spec.context_sources import parse_context_sources

        plugins, configs = parse_context_sources(context_sources_raw)
        for candidate_impl in plugins:
            if candidate_impl in supported_impls:
                impl = candidate_impl
            else:
                logger.warning(
                    "Unknown context_sources plugin %r; expected one of %s",
                    candidate_impl,
                    sorted(supported_impls),
                )
        for cfg in configs.values():
            candidate_base = cfg.get("base_dir")
            if isinstance(candidate_base, str) and candidate_base.strip():
                rel_base = candidate_base
            if "auto_inject" in cfg:
                auto_inject_scripts = bool(cfg.get("auto_inject"))
            if "pin_activated" in cfg:
                pin_activated = bool(cfg.get("pin_activated"))
            if "allow_unload" in cfg:
                allow_unload = bool(cfg.get("allow_unload"))
            if "auto_load" in cfg:
                auto_load = bool(cfg.get("auto_load"))

    for entry in _iter_skill_plugin_entries(manifest):
        candidate_impl = _entry_skill_impl(entry)
        if candidate_impl:
            normalized = candidate_impl.strip().lower()
            if normalized in supported_impls:
                impl = normalized
            else:
                logger.warning(
                    "Unknown skill impl %r; expected one of %s",
                    candidate_impl,
                    sorted(supported_impls),
                )
        candidate_base = _entry_skill_base_dir(entry)
        if candidate_base:
            rel_base = candidate_base

    if env_impl:
        if env_impl in supported_impls:
            impl = env_impl
        else:
            logger.warning("Unknown MAS_SKILL_IMPL %r; expected one of %s", env_impl, sorted(supported_impls))

    resolved_base = default_base_dir
    if rel_base:
        p = Path(rel_base)
        resolved_base = p.resolve() if p.is_absolute() else ((relative_base_dir or default_base_dir) / p).resolve()

    return _SkillPluginConfig(
        impl=impl,
        base_dir=resolved_base,
        auto_inject_scripts=auto_inject_scripts,
        pin_activated=pin_activated,
        allow_unload=allow_unload,
        auto_load=auto_load,
    )


def _iter_skill_plugin_entries(manifest: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not manifest:
        return []

    entries: list[dict[str, Any]] = []
    spec = manifest.get("spec") if isinstance(manifest.get("spec"), dict) else {}

    for tools_block in (spec.get("tools"), manifest.get("tools")):
        if not isinstance(tools_block, list):
            continue
        for item in tools_block:
            if not isinstance(item, dict):
                continue
            ref = str(item.get("ref") or "").strip()
            if ref in _SKILL_TOOL_REFS or ref in _SKILL_SHELL_REFS:
                entries.append(item)

    return entries


def _entry_skill_impl(entry: dict[str, Any]) -> str | None:
    impl = entry.get("impl")
    if isinstance(impl, str) and impl.strip():
        return impl
    params = entry.get("params")
    if isinstance(params, dict):
        p_impl = params.get("impl")
        if isinstance(p_impl, str) and p_impl.strip():
            return p_impl
    return None


def _entry_skill_base_dir(entry: dict[str, Any]) -> str | None:
    for key in ("base-dir", "base_dir"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value
    params = entry.get("params")
    if isinstance(params, dict):
        value = params.get("base_dir")
        if isinstance(value, str) and value.strip():
            return value
    return None
