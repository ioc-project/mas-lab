#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""MAS bench integration — default ctl runtime path for mas-lab benchmark."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mas.ctl.adapters.memory_seed import MemorySeed, MemorySeedLoader
from mas.ctl.benchmark.runner_dispatch import is_oasf_document, manifest_kind, mas_manifest_path
from mas.ctl.cli.obs_flags import resolve_observability_config
from mas.ctl.compile import fill_agent_defaults
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.compose.runner import ComposeRequest, compose_run
from mas.ctl.deployment.runtime_id import DEFAULT_RUNTIME_ID
from mas.ctl.executor.mas_session import (
    agent_manifest_label,
    bind_hitl_responders,
    entry_agent_id,
    materialize_mas_compose,
    open_single_agent_chains,
    prepare_delegation_entry_session,
    resolve_entry_pattern_plugin_id,
    wire_peer_delegation,
)
from mas.ctl.executor.stacks import ChainHandles, ChainStartError, bind_drain_timeout, reset_drain_timeout
from mas.ctl.executor.subagent_spawner import wire_subagent_spawning
from mas.ctl.infra.bind import BindError, bind_session, flavour_spec_of
from mas.ctl.infra.identities import agency_ids, declared_entry_id
from mas.ctl.infra.resolve import resolve_infra_refs
from mas.ctl.manifest.agency_groups import group_members
from mas.ctl.paths import OverlayRefEntry, resolve_overlay_ref_entries
from mas.ctl.session.bootstrap import InstantiationOptions, hitl_contract_for_mode, instantiate_runtime
from mas.ctl.session.controller import ConversationConfig, SessionController, close_observability
from mas.ctl.session.flavour_control import ControlError, control_search_dirs, session_flavour_with_controls
from mas.ctl.session.loop import loop_binding, loop_from_spec
from mas.ctl.session.observability import obs_config_to_binding
from mas.ctl.workspace.config import UserConfig, WorkspaceConfig, merge_infra_refs
from mas.lab.manifest.load import (
    agent_manifest_from_path,
    entry_agent_from_compose,
    is_loaded_mas_raw,
    merge_stacked_entry_agent_manifest,
    should_merge_stacked_entry_agent_config,
)
from mas.lab.runners.constants import DEFAULT_LAB_RUNNER_ID
from mas.lab.runners.protocol import RunArtifact, RunResult
from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ControllerTarget:
    instance: Any
    store: Any
    manifest: dict[str, Any]
    manifest_path: Path
    topology: str | None = None
    obs_recorder: Any = None
    obs_pipeline: Any = None
    scoped_recorders: Any = ()
    session_id: str = ""
    working_memory_registry: Any = None
    # The Flavour chains the run opened; closed after the run.
    chains: ChainHandles = field(default_factory=ChainHandles)
    # The entry agent's turn lock in ``chains``: the run's turns and requests over a chain take it.
    turn_guard: Any = None
    # The entry agent's inbox when its turn end is set: the user's input runs as a turn of it (a ring starts here).
    turn_end_inbox: Any = None
    # True when an inbox serves the entry agent (a pattern that needs one runs only there).
    inbox: bool = False
    # The run's bound infra: the ``Sandbox`` row each agent's tool bodies run in.
    infra: Any = None


def _resolve_ref(ref: str | Path, anchor: Path) -> Path:
    p = Path(ref)
    return p if p.is_absolute() else (anchor / p).resolve()


def _attach_tool_fixtures(instances: Any, tool_fixtures: Any, params: dict[str, Any] | None = None) -> None:
    """Expose the run's dataset fixtures (``ctx.tool_fixtures``) and overlay params (``ctx.runtime_params``)."""
    for instance in instances:
        ctx = getattr(getattr(instance, "driver", None), "ctx", None)
        if ctx is None:
            continue
        if tool_fixtures is not None:
            ctx.tool_fixtures = tool_fixtures
        if params:
            ctx.runtime_params = dict(params)


def _checkpoint_path(checkpoint_load: Any, anchor: Path) -> Path | None:
    if checkpoint_load is None:
        return None
    if isinstance(checkpoint_load, str):
        return _resolve_ref(checkpoint_load, anchor)
    if isinstance(checkpoint_load, dict):
        path_ref = checkpoint_load.get("path") or checkpoint_load.get("ref")
        if path_ref:
            return _resolve_ref(str(path_ref), anchor)
    return None


def _memory_seeds_from_run_input(
    memory_seeds: list[dict[str, Any]] | None,
) -> list[MemorySeed]:
    if not memory_seeds:
        return []
    return MemorySeedLoader.load_data(memory_seeds)


def _manifest_kind_on_disk(spec_path: Path) -> str:
    from mas.runtime.secrets import load_checked_document

    try:
        doc = load_checked_document(spec_path)
    except (FileNotFoundError, OSError):
        return ""
    return manifest_kind(doc or {})


def bench_obs_config(
    output_dir: Path,
    manifest: dict[str, Any],
    manifest_path: Path,
    *,
    mas_config: dict[str, Any] | None = None,
    flavour: Any = None,
) -> tuple[Path, Any]:
    """Return ``(events_path, obs_cfg)`` for one bench run output dir."""
    from mas.ctl.session.manifest_config import mas_id_from_manifest

    output_dir.mkdir(parents=True, exist_ok=True)
    events_path = output_dir / "traces" / "events.jsonl"
    events_path.parent.mkdir(parents=True, exist_ok=True)
    mas_id = mas_id_from_manifest(mas_config) if mas_config else mas_id_from_manifest(manifest)

    agent_id = agent_manifest_label(manifest, manifest_path)
    entry_id = declared_entry_id(mas_config) if mas_config else agent_id
    groups = None
    if mas_config:
        groups = group_members(mas_config)
    obs_cfg = resolve_observability_config(
        record=True,
        events_file=str(events_path),
        agent_id=agent_id,
        mas_id=mas_id,
        manifest=manifest,
        flavour_spec=flavour_spec_of(flavour) if flavour else None,
        entry_id=entry_id,
        groups=groups,
    )
    return events_path, obs_cfg


def _events_artifacts(events_path: Path, manifest: dict[str, Any], manifest_path: Path) -> list[RunArtifact]:
    if events_path.is_file() and events_path.stat().st_size > 0:
        return [
            RunArtifact(
                kind="events",
                path=events_path,
                meta={"agent_id": agent_manifest_label(manifest, manifest_path)},
            )
        ]
    return []


def ensure_live_otel_span_files(events_path: Path, obs_cfg: Any) -> None:
    """Backfill otel/observe JSONL span exports from events.jsonl when missing."""
    import logging

    logger = logging.getLogger(__name__)
    plugins = list(getattr(obs_cfg, "plugins", None) or [])
    norm = {(p or "").split("@")[0].replace("-", "_") for p in plugins}
    if not norm.intersection({"otel", "observe_sdk", "ioa_observe"}):
        return
    if not events_path.is_file() or events_path.stat().st_size == 0:
        return

    traces_dir = events_path.parent
    targets: list[Path] = []
    if "otel" in norm:
        targets.append(traces_dir / "otel_sdk_spans.jsonl")
    if norm.intersection({"observe_sdk", "ioa_observe"}):
        targets.append(traces_dir / "observe_sdk_spans.jsonl")

    try:
        from mas.runtime.registry import import_late

        import_late(
            "mas.library.telemetry.conversion.exporter",
            "mas.library.telemetry.conversion.layers",
            "mas.library.telemetry.conversion.replay",
        )
        from mas.library.telemetry.conversion.exporter import OTEL_AVAILABLE
        from mas.library.telemetry.conversion.layers import parse_export_layers
        from mas.library.telemetry.conversion.replay import replay_events_file
    except ImportError:
        return
    if not OTEL_AVAILABLE:
        return

    otel_cfg = (obs_cfg.plugin_configs or {}).get("otel") or {}
    mas_name = str(obs_cfg.mas_id or "")
    layers = parse_export_layers(otel_cfg)

    def _span_line_count(path: Path) -> int:
        if not path.is_file() or path.stat().st_size == 0:
            return 0
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())

    for dest in targets:
        live_count = _span_line_count(dest)
        if live_count > 0:
            # Live plugin already wrote spans — don't overwrite.
            logger.debug("Span export already present (%d spans): %s", live_count, dest)
            continue
        try:
            replay_events_file(
                events_path,
                dest,
                app_name=mas_name,
                export_layers=layers,
            )
            logger.info("Backfilled span export: %s (%d spans)", dest, _span_line_count(dest))
        except Exception:
            logger.warning("Failed to materialize span export %s", dest, exc_info=True)


def _resolve_overlay_paths(
    overlay_refs: list[OverlayRefEntry],
    *,
    manifest_path: Path,
    overlays_dir: Path | None = None,
    base_dir: Path | None = None,
) -> list[Path]:
    if not overlay_refs:
        return []
    return list(
        resolve_overlay_ref_entries(
            overlay_refs,
            manifest_dir=manifest_path.parent,
            overlays_dir=overlays_dir,
            base_dir=base_dir,
        )
    )


class MasBenchRunner:
    """Execute agent prompts via v2 SessionController (bench harness integration)."""

    runner_id: str = DEFAULT_LAB_RUNNER_ID

    def run(
        self,
        prompt: str,
        *,
        config: dict[str, Any],
        spec_path: Path,
        output_dir: Path,
        run_input: Any = None,
        run_seed: int = 0,
        infra_refs: list[str] | None = None,
        mas_path: Path | None = None,
        overlay_refs: list[OverlayRefEntry] | None = None,
        overlays_dir: Path | None = None,
        overlay_base_dir: Path | None = None,
        flavour: Any = None,
        **kwargs: Any,
    ) -> RunResult:
        from mas.lab.inputs import RunInput

        ri: RunInput | None = run_input if isinstance(run_input, RunInput) else None

        queries = ri.scripted_queries() if ri else ([prompt] if prompt else [])
        turns = ri.scripted_turns() if ri else list(queries)
        if not queries:
            return RunResult(content="", status="error", error="no user messages in run input")

        memory_seeds = _memory_seeds_from_run_input(ri.memory_seeds if ri else None)
        checkpoint_load = ri.checkpoint_load if ri else None
        checkpoint_save = ri.checkpoint_save if ri else False
        tool_fixtures = ri.tool_fixtures if ri else None
        run_params = config.get("params") if isinstance(config.get("params"), dict) else None

        checkpoint_path = _checkpoint_path(checkpoint_load, spec_path.parent)
        checkpoint_dir = output_dir / "checkpoints" if checkpoint_save else None

        _infra = list(infra_refs or [])
        _overlay_refs: list[OverlayRefEntry] = list(overlay_refs or [])
        _overlays_dir = overlays_dir
        _overlay_base = overlay_base_dir

        experiment_default_model = kwargs.get("experiment_default_model")
        experiment_model_slots = kwargs.get("experiment_model_slots")
        controls = list(kwargs.get("controls") or ())
        run_overrides = list(kwargs.get("overrides") or ())
        batch_cache = kwargs.get("batch_cache")
        if not experiment_default_model and isinstance(experiment_model_slots, dict):
            from mas.runtime.spec.model_ref import SLOT_MAIN, slot_model

            experiment_default_model = slot_model(experiment_model_slots, SLOT_MAIN)
        from mas.runtime.driver.run_seed import bind_run_seed, reset_run_seed
        from mas.runtime.spec.batch_cache import bind_batch_cache, reset_batch_cache

        _cache_token = bind_batch_cache(batch_cache) if batch_cache is not None else None
        _seed_token = bind_run_seed(kwargs.get("model_seed"))
        _drain_token = bind_drain_timeout(kwargs.get("drain_timeout"))
        try:
            try:
                resolved = self._resolve_target(
                    config=config,
                    spec_path=spec_path,
                    mas_path=mas_path,
                    overlay_refs=_overlay_refs,
                    overlays_dir=_overlays_dir,
                    overlay_base_dir=_overlay_base,
                    infra_refs=_infra,
                    memory_seeds=memory_seeds,
                    checkpoint_path=checkpoint_path,
                    checkpoint_dir=checkpoint_dir,
                    checkpoint_save=checkpoint_save,
                    queries=queries,
                    output_dir=output_dir,
                    run_seed=run_seed,
                    flavour=flavour,
                    experiment_default_model=experiment_default_model,
                    experiment_model_slots=experiment_model_slots if isinstance(experiment_model_slots, dict) else None,
                    workspace_root=kwargs.get("workspace_root"),
                    tool_fixtures=tool_fixtures,
                    run_params=run_params,
                    controls=controls,
                    overrides=run_overrides,
                    batch_cache=batch_cache,
                )
            except ChainStartError as exc:
                return self._with_bench_metadata(
                    RunResult(content="", status="error", error=str(exc)), run_seed=run_seed
                )
            if isinstance(resolved, RunResult):
                return self._with_bench_metadata(resolved, run_seed=run_seed)

            if ri is not None and ri.media_blobs:
                from mas.ctl.media import DirectoryMediaStore, media_directory
                from mas.runtime.contracts.content_types import media_parts

                store_dir = DirectoryMediaStore(media_directory(output_dir))
                for msg in list(ri.user) + list(ri.hitl):
                    for part in media_parts(msg.get("content")):
                        blob = ri.media_blobs.get(str(part.get("sha256") or ""))
                        if blob is not None:
                            store_dir.put(blob, str(part.get("media_type") or ""), str(part.get("name") or ""))

            try:
                result = self._run_controller_turns(
                    instance=resolved.instance,
                    store=resolved.store,
                    config=resolved.manifest,
                    spec_path=resolved.manifest_path,
                    output_dir=output_dir,
                    queries=queries,
                    turns=turns,
                    checkpoint_save=checkpoint_save,
                    checkpoint_path=checkpoint_path,
                    run_seed=run_seed,
                    topology=resolved.topology,
                    session_id=resolved.session_id,
                    working_memory_registry=resolved.working_memory_registry,
                    obs_recorder=resolved.obs_recorder,
                    obs_pipeline=resolved.obs_pipeline,
                    scoped_recorders=resolved.scoped_recorders,
                    flavour=flavour,
                    turn_guard=resolved.turn_guard,
                    turn_end_inbox=resolved.turn_end_inbox,
                    inbox=resolved.inbox,
                    chains=resolved.chains,
                    infra=resolved.infra,
                    run_deadline=kwargs.get("run_deadline"),
                )
            finally:
                resolved.chains.close()
            return self._with_bench_metadata(result, run_seed=run_seed)
        finally:
            reset_drain_timeout(_drain_token)
            reset_run_seed(_seed_token)
            if _cache_token is not None:
                reset_batch_cache(_cache_token)

    @staticmethod
    def _with_bench_metadata(result: RunResult, *, run_seed: int) -> RunResult:
        meta = dict(result.metadata)
        meta.setdefault("runtime_id", DEFAULT_RUNTIME_ID)
        meta.setdefault("run_seed", run_seed)
        meta.setdefault("adapter_plugin", "mas-lab-bench.plugins.mas")
        if result.metadata == meta:
            return result
        return RunResult(
            content=result.content,
            status=result.status,
            error=result.error,
            artifacts=result.artifacts,
            metadata=meta,
        )

    def _resolve_target(
        self,
        *,
        config: dict[str, Any],
        spec_path: Path,
        mas_path: Path | None,
        overlay_refs: list[OverlayRefEntry],
        overlays_dir: Path | None,
        overlay_base_dir: Path | None,
        infra_refs: list[str],
        memory_seeds: list[MemorySeed],
        checkpoint_path: Path | None,
        checkpoint_dir: Path | None,
        checkpoint_save: bool | str,
        queries: list[str],
        output_dir: Path,
        run_seed: int,
        flavour: Any = None,
        experiment_default_model: str | None = None,
        experiment_model_slots: dict[str, str] | None = None,
        workspace_root: Path | None = None,
        tool_fixtures: Any = None,
        run_params: dict[str, Any] | None = None,
        controls: Sequence[str] = (),
        overrides: Sequence[str] = (),
        batch_cache: Any = None,
    ) -> RunResult | _ControllerTarget:
        entry_manifest = config
        entry_manifest_path = spec_path

        resolved_mas_path = mas_path or mas_manifest_path(config, spec_path)
        if resolved_mas_path is None:
            has_oasf_doc = is_oasf_document(config)
            if _manifest_kind_on_disk(spec_path) == "agent" and (is_loaded_mas_raw(config) or not has_oasf_doc):
                entry_manifest, entry_manifest_path = agent_manifest_from_path(
                    spec_path,
                    overlay_refs=overlay_refs,
                    overlays_dir=overlays_dir,
                    overlay_base_dir=overlay_base_dir,
                )
            elif manifest_kind(config) == "agent" and not has_oasf_doc:
                entry_manifest, entry_manifest_path = agent_manifest_from_path(
                    spec_path,
                    overlay_refs=overlay_refs,
                    overlays_dir=overlays_dir,
                    overlay_base_dir=overlay_base_dir,
                )
            if should_merge_stacked_entry_agent_config(config):
                entry_manifest = merge_stacked_entry_agent_manifest(entry_manifest, config)
            if loop_binding(entry_manifest) is not None:
                try:
                    return self._run_with_loop(
                        flavour=flavour,
                        entry_manifest=entry_manifest,
                        entry_manifest_path=entry_manifest_path,
                        queries=queries,
                        output_dir=output_dir,
                        run_seed=run_seed,
                        workspace_root=workspace_root,
                        controls=controls,
                    )
                except (BindError, ControlError, ValueError) as exc:
                    return RunResult(content="", status="error", error=str(exc))
            try:
                return self._standalone_controller_target(
                    flavour=flavour,
                    entry_manifest=entry_manifest,
                    entry_manifest_path=entry_manifest_path,
                    output_dir=output_dir,
                    infra_refs=infra_refs,
                    checkpoint_path=checkpoint_path,
                    checkpoint_dir=checkpoint_dir,
                    experiment_default_model=experiment_default_model,
                    experiment_model_slots=experiment_model_slots,
                    workspace_root=workspace_root,
                    tool_fixtures=tool_fixtures,
                    run_params=run_params,
                    controls=controls,
                    memory_seeds=memory_seeds,
                )
            except (BindError, ControlError) as exc:
                return RunResult(content="", status="error", error=str(exc))

        # Do not prepend observability-native. That overlay is target.kind:
        # Agent; compose now fans it onto every agency row, which would give
        # each agent a private native sink on top of bench_obs_config's
        # shared traces/events.jsonl. The harness already instruments MAS
        # runs via setup_run_observability.
        overlay_paths = _resolve_overlay_paths(
            overlay_refs,
            manifest_path=resolved_mas_path,
            overlays_dir=overlays_dir,
            base_dir=overlay_base_dir,
        )
        compose = compose_run(
            ComposeRequest(
                manifest=resolved_mas_path,
                workspace_root=workspace_root,
                overlay_paths=overlay_paths,
                infra_refs=infra_refs,
                overrides=list(overrides),
                validate=False,
                cache=batch_cache,
            )
        )
        try:
            ids = agency_ids(compose.mas_config)
            flavour = session_flavour_with_controls(
                flavour,
                overlay_paths=overlay_paths,
                controls=controls,
                search_dirs=control_search_dirs(workspace_root, resolved_mas_path.parent, spec_path.parent, Path.cwd()),
            )
            compose.resolved_infra = bind_session(
                compose.resolved_infra, flavour, agent_ids=ids, groups=group_members(compose.mas_config)
            )
        except (BindError, ControlError) as exc:
            return RunResult(content="", status="error", error=str(exc))
        compose.bind.flavour_spec = flavour_spec_of(flavour)
        entry_manifest, entry_manifest_path = entry_agent_from_compose(compose, resolved_mas_path)
        if should_merge_stacked_entry_agent_config(config):
            entry_manifest = merge_stacked_entry_agent_manifest(entry_manifest, config)

        bind = compose.bind
        bind.experiment_default_model = experiment_default_model
        bind.experiment_model_slots = experiment_model_slots
        # Bench runs are unattended: nobody can answer request_human_input.
        bind.hitl_mode = "auto"
        entry = entry_agent_id(compose.mas_config)
        _, obs_cfg = bench_obs_config(
            output_dir,
            entry_manifest,
            entry_manifest_path,
            mas_config=compose.mas_config,
            flavour=flavour,
        )
        bind.obs_config = obs_cfg

        if len(bind.agents) <= 1:
            pattern_plugin_id = resolve_entry_pattern_plugin_id(compose, entry, entry_manifest=entry_manifest)
            instance, store = instantiate_runtime(
                InstantiationOptions(
                    agent_manifest=fill_agent_defaults(
                        entry_manifest,
                        manifest_dir=entry_manifest_path.parent,
                        resolved_infra=compose.resolved_infra,
                    ),
                    manifest_dir=entry_manifest_path.parent,
                    resolved_infra=compose.resolved_infra or ResolvedInfra(),
                    workspace=WorkspaceConfig.load(workspace_root or resolved_mas_path.parent),
                    validate_manifests=False,
                    checkpoint_path=checkpoint_path,
                    checkpoint_dir=checkpoint_dir,
                    pattern_plugin_id=pattern_plugin_id,
                    memory_seeds=list(memory_seeds),
                    experiment_default_model=experiment_default_model,
                    experiment_model_slots=experiment_model_slots,
                    hitl_contract=hitl_contract_for_mode("auto"),
                    events_file=str(output_dir / "traces" / "events.jsonl"),
                    run_dir=output_dir,
                    flavour_spec=flavour_spec_of(flavour),
                    obs_config=obs_cfg,
                    obs_from_cli=True,
                    obs_binding_override=obs_config_to_binding(obs_cfg),
                    parent_spec=compose.mas_config,
                    entry_id=entry,
                ),
            )
            _attach_tool_fixtures([instance], tool_fixtures, run_params)
            chains = open_single_agent_chains(instance, entry, compose.resolved_infra)
            return _ControllerTarget(
                instance,
                store,
                entry_manifest,
                entry_manifest_path,
                chains=chains,
                turn_guard=chains.turn_lock(entry),
                infra=compose.resolved_infra,
            )

        materialized = materialize_mas_compose(compose, mas_base_dir=resolved_mas_path.parent)

        try:
            try:
                prepared = prepare_delegation_entry_session(
                    materialized,
                    entry_id=entry,
                    entry_manifest=entry_manifest,
                    entry_manifest_path=entry_manifest_path,
                    display=None,
                    verbose=0,
                )
                # Wire delegation onto every OTHER agent that declares its
                # own peers too (not just the entry) — see
                # wire_peer_delegation's docstring: without this, an agent
                # that is itself a delegate can never further delegate.
                wire_peer_delegation(
                    materialized,
                    entry_id=entry,
                    display=None,
                    verbose=0,
                    already_wired={entry},
                    session_id=prepared.session_id,
                    working_memory_registry=getattr(prepared, "working_memory_registry", None),
                )
                # unattended: nobody answers a hold of any agent, so each agent's governance does
                bind_hitl_responders(
                    materialized,
                    prepared,
                    entry_id=entry,
                    declared=declared_entry_id(compose.mas_config),
                    flavour_spec=compose.bind.flavour_spec,
                    interactive=False,
                )
            except KeyError as exc:
                logger.error("Run failed: %s", exc, exc_info=True)
                materialized.stack_handles.close()
                return RunResult(content="", status="error", error=str(exc))

            # The checkpoint is loaded once, with its plugin maps, by the session manager in ``_run_controller_turns``.
            store = self._checkpoint_store(checkpoint_dir, checkpoint_path)

            # Wire every materialized agent (moderator + specialists), not just the
            # entry instance, onto one shared events sink — otherwise delegated
            # sub-agent turns (make_workflow_send) run with no observability
            # attached at all and never reach events.jsonl (see run_mas.py's
            # setup_run_observability, which this mirrors).
            from mas.ctl.adapters.obs.session import SessionObservabilityRecorder
            from mas.ctl.session.observability import setup_run_observability

            instances = dict(materialized.materialized.instances)
            _attach_tool_fixtures(instances.values(), tool_fixtures, run_params)
            shared_pipeline, scoped_recorders = setup_run_observability(
                instances,
                obs_cfg,
                base_dir=output_dir,
                entry_agent_id=entry,
            )
            obs_rec = None
            if shared_pipeline is not None:
                obs_rec = SessionObservabilityRecorder(plugin_set=shared_pipeline, owns_plugin_set=False)

            return _ControllerTarget(
                prepared.instance,
                store,
                prepared.enriched_manifest,
                prepared.manifest_path,
                topology="delegation",
                obs_recorder=obs_rec,
                obs_pipeline=shared_pipeline,
                scoped_recorders=scoped_recorders,
                session_id=prepared.session_id,
                working_memory_registry=getattr(prepared, "working_memory_registry", None),
                chains=materialized.stack_handles,
                turn_guard=materialized.stack_handles.turn_lock(entry),
                turn_end_inbox=materialized.stack_handles.host_of(entry),
                inbox=True,
                infra=compose.resolved_infra,
            )
        except BaseException:
            # The chains opened while the session was prepared: whatever fails after that closes them.
            materialized.stack_handles.close()
            raise

    def _standalone_controller_target(
        self,
        *,
        flavour: Any = None,
        entry_manifest: dict[str, Any],
        entry_manifest_path: Path,
        infra_refs: list[str],
        checkpoint_path: Path | None,
        checkpoint_dir: Path | None,
        experiment_default_model: str | None = None,
        experiment_model_slots: dict[str, str] | None = None,
        workspace_root: Path | None = None,
        tool_fixtures: Any = None,
        run_params: dict[str, Any] | None = None,
        output_dir: Path,
        controls: Sequence[str] = (),
        memory_seeds: Sequence[MemorySeed] = (),
    ) -> _ControllerTarget:
        workspace = WorkspaceConfig.load(workspace_root or entry_manifest_path.parent)
        user = UserConfig.load()
        merged = merge_infra_refs(
            workspace_refs=workspace.effective_infra_refs,
            user_refs=[user.default_infra] if user.default_infra else [],
            cli_refs=list(infra_refs or []),
            workspace_found=workspace.found,
        )
        resolved = resolve_infra_refs(merged, anchor=entry_manifest_path.parent, workspace=workspace, user=user)
        entry_id = agent_manifest_label(entry_manifest, entry_manifest_path)
        flavour = session_flavour_with_controls(
            flavour,
            controls=controls,
            search_dirs=control_search_dirs(workspace_root, entry_manifest_path.parent, Path.cwd()),
        )
        resolved = bind_session(resolved, flavour, agent_ids=[entry_id])
        pattern_plugin_id = resolve_entry_pattern_plugin_id(None, entry_id, entry_manifest=entry_manifest)
        # The run's own events file, whatever ``observability`` the agent or a Control names: without it a
        # ``native`` entry the manifest carries builds its sink at its own default path and the run has no events.
        events_path, obs_cfg = bench_obs_config(output_dir, entry_manifest, entry_manifest_path, flavour=flavour)
        instance, store = instantiate_runtime(
            InstantiationOptions(
                agent_manifest=fill_agent_defaults(
                    entry_manifest, manifest_dir=entry_manifest_path.parent, resolved_infra=resolved
                ),
                manifest_dir=entry_manifest_path.parent,
                resolved_infra=resolved,
                workspace=workspace,
                validate_manifests=False,
                checkpoint_path=checkpoint_path,
                checkpoint_dir=checkpoint_dir,
                pattern_plugin_id=pattern_plugin_id,
                memory_seeds=list(memory_seeds),
                experiment_default_model=experiment_default_model,
                experiment_model_slots=experiment_model_slots,
                hitl_contract=hitl_contract_for_mode("auto"),
                events_file=str(events_path),
                run_dir=output_dir,
                flavour_spec=flavour_spec_of(flavour),
                obs_config=obs_cfg,
                obs_from_cli=True,
                obs_binding_override=obs_config_to_binding(obs_cfg),
            ),
        )
        _attach_tool_fixtures([instance], tool_fixtures, run_params)
        session_id = str(uuid.uuid4())
        working_memory_registry = WorkingMemoryRegistry()
        # Without this the tool is advertised but has no contract behind it.
        wire_subagent_spawning(
            getattr(getattr(instance, "driver", None), "engine", None),
            materialized=SimpleNamespace(instances={entry_id: instance}, bus=None),
            manifest=entry_manifest,
            manifest_dir=entry_manifest_path.parent,
            parent_agent_id=entry_id,
            session_id=session_id,
            working_memory_registry=working_memory_registry,
            flavour_spec=flavour_spec_of(flavour),
            entry_id=entry_id,
        )
        chains = open_single_agent_chains(instance, entry_id, resolved)
        return _ControllerTarget(
            instance,
            store,
            entry_manifest,
            entry_manifest_path,
            session_id=session_id,
            working_memory_registry=working_memory_registry,
            chains=chains,
            turn_guard=chains.turn_lock(entry_id),
            infra=resolved,
        )

    def _run_with_loop(
        self,
        *,
        flavour: Any,
        entry_manifest: dict[str, Any],
        entry_manifest_path: Path,
        queries: list[str],
        output_dir: Path,
        run_seed: int,
        workspace_root: Path | None,
        controls: Sequence[str],
    ) -> RunResult:
        """Run a standalone agent whose ``spec.loop`` names an agent loop (a harness, not the kernel loop).

        The turns, the events file and the result keep the shape of a kernel run; governance (the Controls)
        judges each task at the boundary, and a refused or failed task is an error result.
        """
        from mas.ctl.session.inbox import LoopInbox
        from mas.ctl.session.observability import setup_observability
        from mas.runtime.contracts.agent_loop import LoopError

        flavour = session_flavour_with_controls(
            flavour,
            controls=controls,
            search_dirs=control_search_dirs(workspace_root, entry_manifest_path.parent, Path.cwd()),
        )
        host = loop_from_spec(
            entry_manifest,
            manifest_dir=entry_manifest_path.parent,
            flavour_spec=flavour_spec_of(flavour),
        )
        events_path, obs_cfg = bench_obs_config(output_dir, entry_manifest, entry_manifest_path, flavour=flavour)
        host.recorder = setup_observability(host.shell, obs_cfg, base_dir=output_dir)
        session_id = str(uuid.uuid4())
        inbox = LoopInbox(str((entry_manifest.get("metadata") or {}).get("name") or "agent"), host.loop)
        text = ""
        try:
            for turn, query in enumerate(queries, start=1):
                text = inbox.put(
                    query, key=session_id, caller="", turn_id=f"u{turn}", parent_call_id="", upstream=None
                ).text
        except LoopError as exc:
            return RunResult(content="", status="error", error=str(exc))
        finally:
            inbox.close()
            host.close()
            ensure_live_otel_span_files(events_path, obs_cfg)
        return RunResult(
            content=text,
            status="ok",
            artifacts=_events_artifacts(events_path, entry_manifest, entry_manifest_path),
            metadata={
                "run_seed": run_seed,
                "turns": len(queries),
                "session_id": session_id,
                "loop": host.loop.loop_id,
            },
        )

    @staticmethod
    def _checkpoint_store(
        checkpoint_dir: Path | None,
        checkpoint_path: Path | None,
    ):
        from mas.ctl.adapters.checkpoint import JsonCheckpointStore

        if checkpoint_dir is not None:
            return JsonCheckpointStore(checkpoint_dir)
        if checkpoint_path is not None:
            return JsonCheckpointStore(checkpoint_path.parent)
        return None

    def _run_controller_turns(
        self,
        *,
        instance: Any,
        store: Any,
        config: dict[str, Any],
        spec_path: Path,
        output_dir: Path,
        queries: list[str],
        turns: list[Any] | None = None,
        checkpoint_save: bool | str,
        checkpoint_path: Path | None,
        run_seed: int,
        topology: str | None = None,
        session_id: str = "",
        working_memory_registry: Any = None,
        obs_recorder: Any = None,
        obs_pipeline: Any = None,
        scoped_recorders: Any = (),
        flavour: Any = None,
        turn_guard: Any = None,
        turn_end_inbox: Any = None,
        inbox: bool = False,
        chains: ChainHandles | None = None,
        infra: Any = None,
        run_deadline: float | None = None,
    ) -> RunResult:
        """``run_deadline`` (``time.monotonic()``): when the attempt's ``executor.timeout`` ends. Each turn and the
        inbox drain get only the time left; at the deadline the running turn is cancelled and the run is an error."""
        from mas.ctl.session.observability import setup_observability
        from mas.ctl.ui.stdout import StdoutConversationDisplay

        events_path, obs_cfg = bench_obs_config(output_dir, config, spec_path, flavour=flavour)
        obs_rec = (
            obs_recorder if obs_recorder is not None else setup_observability(instance, obs_cfg, base_dir=output_dir)
        )

        display = StdoutConversationDisplay(show_labels=False, verbose=0)
        controller = SessionController(
            instance=instance,
            display=display,
            obs_recorder=obs_rec,
            checkpoint_store=store,
            agent_id=agent_manifest_label(config, spec_path),
            config=ConversationConfig(
                single_turn=len(queries) == 1,
                save_checkpoint_each_turn=bool(checkpoint_save),
            ),
            session_id=session_id,
            working_memory_registry=working_memory_registry,
            turn_guard=turn_guard,
            turn_end_inbox=turn_end_inbox,
            inbox=inbox,
        )
        from mas.ctl.session.manager import SessionManager

        session_manager = SessionManager(checkpoint_store=store, infra=infra)
        managed_session = session_manager.create(
            instance,
            controller,
            config,
            session_id=session_id or None,
            working_memory_registry=working_memory_registry,
        )
        if checkpoint_path is not None and store is not None:
            session_manager.restore_checkpoint(
                managed_session,
                checkpoint_path,
                manifest_content=config,
            )
        controller.managed_session = managed_session
        contents = list(turns) if turns is not None else list(queries)
        if len(contents) < len(queries):
            contents.extend(queries[len(contents) :])

        def left() -> float | None:
            return None if run_deadline is None else run_deadline - time.monotonic()

        outcome = ("success", "")  # how the run ends, as the trace's end event says it
        try:
            try:
                results = [
                    controller.run_turn(q, content=content if content != q else None, timeout_s=left())
                    for q, content in zip(queries, contents, strict=False)
                ]
                if chains is not None:
                    chains.drain(timeout_s=left())  # an async inbox may still hold work when the entry has answered
            except Exception as exc:
                if run_deadline is None or time.monotonic() < run_deadline:
                    outcome = ("error", str(exc))
                    raise
                # the finally blocks cancel what still runs: the turn's loop, then the inboxes (``chains.close``)
                outcome = ("timeout", "run reached its executor.timeout")
                return RunResult(content="", status="error", error=outcome[1])
            finally:
                close_observability(controller, *outcome)
                for recorder in scoped_recorders:
                    recorder.close(*outcome)
                if obs_pipeline is not None:
                    obs_pipeline.close(*outcome)
                ensure_live_otel_span_files(events_path, obs_cfg)

            if checkpoint_save and store is not None:
                label = checkpoint_save if isinstance(checkpoint_save, str) else "final"
                final_path = session_manager.checkpoint(managed_session.session_id, label=label)
                logger.info("Saved final checkpoint: %s", final_path)
        finally:
            # The run is over: its tool connections end with it, not with the process. A fixture the run reached stops
            # next, and a connection left open would retry against a server that is gone.
            instance.stop()

        text = run_answer(results[-1].text if results else "", chains)
        error = run_failure(chains) or (turn_failure(results[-1]) if results else "")

        meta: dict[str, Any] = {"run_seed": run_seed, "turns": len(queries)}
        if topology:
            meta["topology"] = topology
        if error and (failure_class := run_failure_class(chains, results[-1] if results else None)):
            meta["failure_class"] = failure_class

        return RunResult(
            content=text,
            status="error" if error else "ok",
            error=error or None,
            artifacts=_events_artifacts(events_path, config, spec_path),
            metadata={**meta, "session_id": managed_session.session_id},
        )


def run_answer(last_text: str, chains: ChainHandles | None) -> str:
    """What ``reply`` told the user, in order (``mas-ctl run-mas`` prints the same), else the last turn's text."""
    said = [text for to, _sender, text in chains.answers if to == "user"] if chains is not None else []
    return "\n\n".join(said) if said else last_text


def turn_failure(turn: Any) -> str:
    """The text of a turn that ended with ``finish_reason=error`` (a model call cut at the token limit, a refused
    call), or ``""``. Such a run is an error, not an ``ok`` run whose answer is the error text."""
    responses = getattr(turn, "responses", None) or list(getattr(getattr(turn, "trace", None), "client_responses", ()))
    for resp in responses:
        if getattr(resp, "finish_reason", "stop") == "error" and str(getattr(resp, "content", "")).strip():
            return str(resp.content).strip()
    return ""


def run_failure(chains: ChainHandles | None) -> str:
    """Why the run failed, or ``""``: a user was told that a turn failed (a ``turn_end`` ``error`` action)."""
    told = [text for to, _sender, text, _cls in chains.mailbox.failures if to == "user"] if chains is not None else []
    return told[-1] if told else ""


def run_failure_class(chains: ChainHandles | None, last_turn: Any = None) -> str:
    """The failure class (``fatal``, ``transient``...) of what ended the run: the class a user was told of, else the
    class of the last turn's error. ``""`` when the failure had none."""
    told = [cls for to, _sender, _text, cls in chains.mailbox.failures if to == "user"] if chains is not None else []
    if told and told[-1]:
        return told[-1]
    for resp in getattr(getattr(last_turn, "trace", None), "client_responses", ()) or ():
        if getattr(resp, "finish_reason", "stop") == "error" and getattr(resp, "failure_class", ""):
            return resp.failure_class
    return ""


def select_mas_runner(*, runtime_id: str | None = None) -> MasBenchRunner:
    """Return the default MAS bench runner.

    ``runtime_id`` is reserved for future multi-runtime selection; ignored today.
    """
    del runtime_id
    return MasBenchRunner()
