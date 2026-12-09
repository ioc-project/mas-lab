#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl serve — dedicated process for one agent_expose endpoint."""

from __future__ import annotations

from pathlib import Path

import click
from mas.ctl.cli.bind_flags import (
    bind_option,
    connect_option,
    control_option,
    events_sink_option,
    listen_option,
    no_control_dir_option,
    with_connects,
)
from mas.ctl.cli.obs_flags import observability_options, resolve_observability_config
from mas.ctl.compile import fill_agent_defaults
from mas.ctl.env import load_dotenv
from mas.ctl.infra.resolve import application_endpoint_is_deployed
from mas.ctl.runtime_cli import load_merged_agent_manifest
from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
from mas.ctl.session.exposure import expose_agent
from mas.ctl.session.flavour import FlavourError, resolve_session_flavour
from mas.ctl.session.infra_resolve import resolve_session_infra
from mas.ctl.session.loop import loop_binding, loop_from_spec
from mas.ctl.session.manifest_config import require_agent_id_from_manifest
from mas.ctl.session.observability import cli_replaced_plugin_set, obs_config_to_binding, setup_observability
from mas.ctl.workspace.config import UserConfig, WorkspaceConfig


@click.command(name="serve")
@click.argument("agent", type=click.Path(exists=True, dir_okay=False, path_type=Path))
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
@listen_option
@click.option(
    "--infra-ref",
    "infra_refs_cli",
    multiple=True,
    help="Infrastructure manifest/bundle containing the agent's exposed Application endpoint",
)
@click.option(
    "--cache-read-only",
    is_flag=True,
    help="Answer only from the recorded answers: never call the LLM, never write the cache, "
    "fail at once on an unrecorded prompt. Needs no API key.",
)
@click.option(
    "--flavour",
    default=None,
    help="Flavour: bundled name local or prod, or a Flavour YAML path. Omitted: local.",
)
@click.option(
    "--control-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="Advertise ControlContract so mas-ctl control can attach by A2A contextId "
    "(default: $XDG_RUNTIME_DIR/mas-ctl, else /var/run/mas-ctl, else temp)",
)
@no_control_dir_option
@observability_options
def serve_agent_cmd(
    agent: Path,
    overlays: tuple[str, ...],
    overrides: tuple[str, ...],
    connects: tuple[str, ...],
    binds: tuple[str, ...],
    controls: tuple[str, ...],
    event_sinks: tuple[str, ...],
    listens: tuple[str, ...],
    infra_refs_cli: tuple[str, ...],
    cache_read_only: bool,
    flavour: str | None,
    control_dir: Path | None,
    no_control: bool,
    events: bool | None,
    events_file: str | None,
    events_stdout: bool,
    events_format: str | None,
    transport_observability: tuple[str, ...] = (),
) -> None:
    """Serve an agent through the agent_expose plugin selected by its infra endpoint."""
    from mas.ctl.paths import manifest_cwd

    overrides = with_connects(connects=connects, binds=binds, overrides=overrides, listens=listens)
    from mas.ctl.session.flavour import flavour_argument

    flavour = flavour_argument(flavour)
    with manifest_cwd(agent, overlay_paths=overlays) as session:
        load_dotenv(cwd=session.original_cwd, manifest_dir=session.manifest_dir)
        workspace = WorkspaceConfig.load(session.manifest_dir or session.original_cwd)
        workspace = workspace.with_cli_overrides(overrides)
        cache_read_only = cache_read_only or workspace.cache_read_only
        user = UserConfig.load()
        manifest, pattern_plugin_id = load_merged_agent_manifest(
            session.local_manifest,
            manifest_dir=session.manifest_dir,
            overlays=tuple(str(path) for path in session.overlays),
            overrides=overrides,
        )
        if manifest is None:
            raise click.ClickException("serve requires an agent manifest")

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
        except FlavourError as error:
            raise click.BadParameter(str(error), param_hint="--flavour") from error

        infra = resolve_session_infra(
            manifest,
            workspace,
            user,
            infra_refs_cli=infra_refs_cli,
            overrides=overrides,
            runtime_refs_cli=(),
            anchor=session.manifest_dir or session.original_cwd,
            with_interceptors=True,
        )
        agent_id = require_agent_id_from_manifest(manifest)
        from mas.ctl.infra.bind import BindError, bind_session
        from mas.ctl.session.flavour_control import ControlError, attach_overlay_controls

        try:
            attach_overlay_controls(flavour_spec, tuple(str(path) for path in session.overlays))
            from mas.ctl.executor.mas_session import standalone_peer_ids

            peers = standalone_peer_ids(manifest, agent_id)
            infra = bind_session(infra, flavour_spec, agent_ids=[agent_id, *peers])
        except (BindError, ControlError) as exc:
            raise click.ClickException(str(exc)) from exc
        if agent_id in infra.agent_chains:
            raise click.ClickException(
                f"Agent {agent_id!r} rides the Flavour chain {infra.agent_chains[agent_id][0]['row']!r}; "
                "serve hosts an agent behind its own listener, so run it with run-mas instead"
            )
        manifest = fill_agent_defaults(manifest, manifest_dir=session.manifest_dir, resolved_infra=infra)
        endpoint = infra.applications.get(agent_id)
        if endpoint is None or not application_endpoint_is_deployed(endpoint):
            raise click.ClickException(
                f"No listening infra Application endpoint named {agent_id!r}; set usage: listen "
                "or usage: [connect, listen] "
                "in workspace infra_refs or pass --infra-ref"
            )

        obs_config = resolve_observability_config(
            events=events,
            events_file=events_file,
            events_stdout=events_stdout,
            events_format=events_format,
            transport_observability=transport_observability,
            agent_id=agent_id,
            manifest=manifest,
            flavour_spec=flavour_spec,
            resolved_infra=infra,
            entry_id=agent_id,
        )
        replaced = cli_replaced_plugin_set(events, events_format)
        if loop_binding(manifest) is not None:
            _serve_with_loop(
                manifest,
                endpoint,
                session=session,
                flavour_spec=flavour_spec,
                obs_config=obs_config,
                replaced=replaced,
            )
            return
        instance, _ = instantiate_runtime(
            InstantiationOptions(
                pattern_plugin_id=pattern_plugin_id,
                agent_manifest=manifest,
                manifest_dir=session.manifest_dir,
                resolved_infra=infra,
                workspace=workspace,
                cache_read_only=cache_read_only,
                flavour_spec=flavour_spec,
                events_file=obs_config.events_file,
                obs_from_cli=replaced,
                obs_binding_override=obs_config_to_binding(obs_config) if replaced else None,
                obs_config=obs_config,
            )
        )
        recorder = setup_observability(
            instance,
            obs_config,
            base_dir=session.manifest_dir or session.original_cwd,
        )
        from mas.ctl.executor.mas_session import open_single_agent_chains

        # the peers this agent's own spec declares, reached the way the Flavour binds them
        peer_handles = open_single_agent_chains(
            instance,
            agent_id,
            infra,
            manifest=manifest,
            manifest_dir=Path(session.manifest_dir) if session.manifest_dir else None,
        )
        from mas.ctl.session.control_dir import default_control_dir

        try:
            expose_agent(
                instance,
                manifest,
                endpoint,
                blocking=True,
                control_dir=None if no_control else (control_dir or default_control_dir()),
                flavour_spec=flavour_spec,
            )
        finally:
            peer_handles.close()
            if recorder is not None:
                recorder.close()


def _serve_with_loop(manifest, endpoint, *, session, flavour_spec, obs_config, replaced) -> None:
    """Serve an agent whose ``spec.loop`` names an agent_loop: no kernel, the same listener and boundary."""
    try:
        host = loop_from_spec(
            manifest,
            manifest_dir=session.manifest_dir,
            flavour_spec=flavour_spec,
            obs_binding_override=obs_config_to_binding(obs_config) if replaced else None,
            obs_from_cli=replaced,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    host.recorder = setup_observability(host.shell, obs_config, base_dir=session.manifest_dir or session.original_cwd)
    try:
        expose_agent(None, manifest, endpoint, blocking=True, loop=host.loop, flavour_spec=flavour_spec)
    finally:
        host.close()
