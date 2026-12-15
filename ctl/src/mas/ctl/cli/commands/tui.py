#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl tui — curses UI with same bootstrap as chat."""

from __future__ import annotations

from pathlib import Path

import click
from mas.ctl.cli.bind_flags import bind_option, connect_option, control_option, events_sink_option, with_connects
from mas.ctl.cli.obs_flags import observability_options, resolve_observability_config
from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
from mas.ctl.session.controller import ConversationConfig, close_observability
from mas.ctl.session.hitl_config import resolve_hitl_from_manifest
from mas.ctl.session.manifest_config import require_agent_id_from_manifest
from mas.ctl.session.observability import cli_replaced_plugin_set, obs_config_to_binding, setup_observability
from mas.ctl.ui.curses_app import build_curses_controller, run_curses_session


@click.command("tui")
@click.argument("manifest", required=False)
@click.option("-o", "--overlay", "overlays", multiple=True, type=click.Path())
@click.option(
    "--override",
    "overrides",
    multiple=True,
    metavar="PATH=VALUE",
    help="Schema-validated overlay override (repeatable; applied last).",
)
@connect_option
@bind_option
@control_option
@events_sink_option
@click.option("--pattern", default=None)
@click.option(
    "--flavour",
    default=None,
    help="Flavour: bundled name local, prod or prod-hardened, or a Flavour YAML path. Omitted: local.",
)
@click.option("--single-turn", is_flag=True)
@click.option("--memory-seed", default=None, type=click.Path(exists=True))
@click.option(
    "--infra-ref",
    "--infra",
    "infra_refs_cli",
    multiple=True,
    help="Infrastructure bundle ref",
)
@click.option(
    "--runtime-ref",
    "runtime_refs_cli",
    multiple=True,
    help="RuntimeEngine manifest ref",
)
@click.option("--no-validate", is_flag=True)
@click.option(
    "--model",
    default=None,
    help="Override spec.models for this run",
)
@click.option(
    "--max-tokens",
    type=click.IntRange(min=1),
    default=None,
    help="Alias of --override 'agent:spec.models[*].max_tokens=N' (applied before explicit --override)",
)
@observability_options
@click.pass_context
def tui_cmd(
    ctx: click.Context,
    manifest: str | None,
    overlays: tuple[str, ...],
    overrides: tuple[str, ...],
    connects: tuple[str, ...],
    binds: tuple[str, ...],
    controls: tuple[str, ...],
    event_sinks: tuple[str, ...],
    pattern: str | None,
    flavour: str | None,
    single_turn: bool,
    memory_seed: str | None,
    infra_refs_cli: tuple[str, ...],
    runtime_refs_cli: tuple[str, ...],
    no_validate: bool,
    model: str | None,
    max_tokens: int | None,
    events: bool | None,
    events_file: str | None,
    events_stdout: bool,
    events_format: str | None,
    transport_observability: tuple[str, ...] = (),
) -> None:
    """Curses chat UI — manifest, overlays, infra, and HITL parity with mas-ctl chat."""
    from mas.ctl.compile import fill_agent_defaults
    from mas.ctl.env import load_dotenv
    from mas.ctl.overrides import max_tokens_overrides
    from mas.ctl.paths import manifest_cwd, resolve_overlay_path
    from mas.ctl.runtime_cli import load_merged_agent_manifest
    from mas.ctl.session.infra_resolve import resolve_session_infra
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    overrides = with_connects(
        connects=connects,
        binds=binds,
        overrides=(*max_tokens_overrides(max_tokens), *overrides),
    )

    from mas.ctl.session.flavour import flavour_argument

    flavour = flavour_argument(flavour)
    with manifest_cwd(manifest, overlay_paths=overlays) as session:
        load_dotenv(cwd=session.original_cwd, manifest_dir=session.manifest_dir)
        workspace = WorkspaceConfig.load(session.manifest_dir or session.original_cwd)
        workspace = workspace.with_cli_overrides(overrides)
        user = UserConfig.load()
        overlay_strs = tuple(str(p) for p in session.overlays)
        agent_data, plugin = load_merged_agent_manifest(
            session.local_manifest if manifest else None,
            overlays=overlay_strs,
            overrides=overrides,
            pattern=pattern,
            validate=not no_validate,
        )

        from mas.ctl.session.flavour import FlavourError, resolve_session_flavour

        try:
            flavour_spec = resolve_session_flavour(
                flavour,
                overrides=overrides,
                controls=controls,
                event_sinks=event_sinks,
                search_dirs=[session.original_cwd, session.manifest_dir]
                if session.manifest_dir
                else [session.original_cwd],
            )
        except FlavourError as exc:
            click.echo(f"error: {exc}", err=True)
            raise SystemExit(2) from None

        from mas.ctl.session.flavour_control import ControlError, apply_flavour_controls, attach_overlay_controls

        # Controls attach before anything reads the agent's governance (HITL mode).
        try:
            attach_overlay_controls(flavour_spec, overlay_strs)
            controlled_id = require_agent_id_from_manifest(agent_data)
            agent_data = apply_flavour_controls(
                agent_data,
                flavour_spec,
                agent_id=controlled_id,
                entry_id=controlled_id,
                search_dirs=[session.manifest_dir] if session.manifest_dir else (),
            )
        except ControlError as exc:
            click.echo(f"error: {exc}", err=True)
            raise SystemExit(1) from None

        hitl_responder, _hitl_terminal = resolve_hitl_from_manifest(
            agent_data,
            session_interactive=True,
            flavour_spec=flavour_spec,
            agent_id=controlled_id,
            entry_id=controlled_id,
        )

        def _opt_file(path: str | None) -> Path | None:
            if not path:
                return None
            return resolve_overlay_path(path, orig_cwd=session.original_cwd, manifest_dir=session.manifest_dir)

        resolved_infra = resolve_session_infra(
            agent_data,
            workspace,
            user,
            infra_refs_cli=infra_refs_cli,
            overrides=overrides,
            runtime_refs_cli=runtime_refs_cli,
            anchor=session.manifest_dir or session.original_cwd,
        )
        from mas.ctl.cli.chains import bind_or_exit, single_agent_chains

        agent_id = require_agent_id_from_manifest(agent_data)
        resolved_infra = bind_or_exit(
            resolved_infra,
            flavour_spec,
            agent_id=agent_id,
            manifest=agent_data,
        )
        agent_data = fill_agent_defaults(
            agent_data,
            manifest_dir=session.manifest_dir if manifest else None,
            resolved_infra=resolved_infra,
        )
        obs_cfg = resolve_observability_config(
            events=events,
            events_file=events_file,
            events_stdout=events_stdout,
            events_format=events_format,
            transport_observability=transport_observability,
            agent_id=agent_id,
            manifest=agent_data,
            flavour_spec=flavour_spec,
            resolved_infra=resolved_infra,
            entry_id=agent_id,
        )
        instance, store = instantiate_runtime(
            InstantiationOptions(
                pattern_plugin_id=plugin,
                memory_seed_path=_opt_file(memory_seed),
                validate_manifests=not no_validate,
                agent_manifest=agent_data,
                manifest_dir=session.manifest_dir if manifest else None,
                resolved_infra=resolved_infra,
                workspace=workspace,
                runtime_refs_cli=runtime_refs_cli,
                model_override=model,
                events_file=obs_cfg.events_file,
                flavour_spec=flavour_spec,
                obs_from_cli=cli_replaced_plugin_set(events, events_format),
                obs_binding_override=(
                    obs_config_to_binding(obs_cfg) if cli_replaced_plugin_set(events, events_format) else None
                ),
                obs_config=obs_cfg,
            ),
            hitl=hitl_responder,
        )

        obs_rec = setup_observability(
            instance,
            obs_cfg,
            base_dir=session.manifest_dir if manifest else session.original_cwd,
        )

        controller = build_curses_controller(instance, single_turn=single_turn)
        controller.obs_recorder = obs_rec
        controller.config = ConversationConfig(single_turn=single_turn)
        infra_lines = list(infra_refs_cli) or workspace.effective_infra_refs or ["local-inproc"]
        from mas.ctl.session.exposure import close_exposures, start_hosted_exposures

        served_id = require_agent_id_from_manifest(agent_data)
        with single_agent_chains(
            instance,
            served_id,
            resolved_infra,
            manifest=agent_data,
            manifest_dir=Path(session.manifest_dir) if session.manifest_dir else None,
        ) as chains:
            controller.turn_guard = chains.turn_lock(served_id)  # a request over the chain waits for your turn
            agent_name = str((agent_data or {}).get("metadata", {}).get("name") or "")
            hosted = {agent_name: instance} if agent_name and agent_data else {}
            handles = start_hosted_exposures(
                hosted,
                resolved_infra.applications,
                hosted_agent_ids=set(hosted),
                manifests={agent_name: agent_data} if hosted else None,
            )
            try:
                run_curses_session(controller, infra_lines=infra_lines)
            finally:
                close_exposures(handles)
                close_observability(controller)
