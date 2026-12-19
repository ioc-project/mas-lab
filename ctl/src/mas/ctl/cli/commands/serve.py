#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl serve — dedicated process for one agent_expose endpoint."""

from __future__ import annotations

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

import click
from mas.ctl.cli.bind_flags import (
    listen_option,
    no_control_dir_option,
    with_connects,
)
from mas.ctl.cli.common_flags import flavour_option, session_configs, session_inputs
from mas.ctl.cli.obs_flags import observability_options, resolve_observability_config
from mas.ctl.compile import fill_agent_defaults
from mas.ctl.harness import HarnessError
from mas.ctl.harness.attach import bound_name, external_member_manifest, harness_loop
from mas.ctl.infra.resolve import application_endpoint_is_deployed
from mas.ctl.runtime_cli import load_merged_agent_manifest
from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
from mas.ctl.session.exposure import expose_agent
from mas.ctl.session.flavour import FlavourError, resolve_session_flavour
from mas.ctl.session.infra_resolve import resolve_session_infra
from mas.ctl.session.loop import loop_binding, loop_from_spec
from mas.ctl.session.manifest_config import require_agent_id_from_manifest
from mas.ctl.session.observability import cli_replaced_plugin_set, obs_config_to_binding, setup_observability


@click.command(name="serve")
@click.argument("agent", type=click.Path(dir_okay=False, path_type=Path))
@session_inputs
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
@flavour_option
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
    """Serve an agent through the agent_expose plugin selected by its infra endpoint.

    AGENT is an Agent manifest. A name that is no file is a member of a MAS that has no Agent spec
    (an agency entry with ``endpoint``): it is served only if the Flavour binds a harness to it
    (``bind.agents.<name>.harness``).
    """
    from mas.ctl.paths import manifest_cwd

    external = not agent.exists()
    if external:
        agent = external_member_manifest(str(agent))

    overrides = with_connects(connects=connects, binds=binds, overrides=overrides, listens=listens)
    from mas.ctl.session.flavour import flavour_argument

    flavour = flavour_argument(flavour)
    with manifest_cwd(agent, overlay_paths=overlays) as session:
        workspace, user = session_configs(session, overrides)
        cache_read_only = cache_read_only or workspace.cache_read_only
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
        on_chain = agent_id in infra.agent_chains or agent_id in infra.agent_input_chains
        served = agent_id in infra.agent_input_chains or "listen" in infra.agent_usage.get(agent_id, [])
        if on_chain and not served:
            raise click.ClickException(
                f"Agent {agent_id!r} rides the Flavour chain {infra.agent_chains[agent_id][0]['row']!r} but is not "
                "served on it: set usage: listen in the Flavour (bind.usage or bind.agents.<id>.usage), "
                "or give it an input chain (bind.agents.<id>.input)"
            )
        manifest = fill_agent_defaults(manifest, manifest_dir=session.manifest_dir, resolved_infra=infra)
        endpoint = infra.applications.get(agent_id)
        if not on_chain and (endpoint is None or not application_endpoint_is_deployed(endpoint)):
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
        if on_chain and loop_binding(manifest) is not None:
            raise click.ClickException(
                f"Agent {agent_id!r} has spec.loop, which serve cannot host on a Flavour chain yet"
            )
        harness = bound_name(agent_id, infra)
        if external and harness is None:
            raise click.ClickException(
                f"{agent_id!r} is no Agent file, and no harness is bound to it: set bind.agents.{agent_id}.harness"
            )
        if harness is not None:
            if on_chain:
                raise click.ClickException(
                    f"Agent {agent_id!r} is bound to a harness, which serve cannot host on a Flavour chain yet"
                )
            try:
                manifest = harness_loop(manifest, infra, agent_id=agent_id, name=harness, external=external)
            except HarnessError as exc:
                raise click.ClickException(str(exc)) from exc
        if loop_binding(manifest) is not None:
            from mas.ctl.run_record import record_run_start

            record_run_start(manifest=session.local_manifest, overlays=session.overlays)  # no kernel: no instances
            _serve_with_loop(
                manifest,
                endpoint,
                session=session,
                flavour_spec=flavour_spec,
                obs_config=obs_config,
                replaced=replaced,
                infra=infra,
                agent_id=agent_id,
            )
            return
        if on_chain and (no_control or control_dir is not None):
            raise click.ClickException(
                f"--no-control and --control-dir apply to an agent_expose endpoint; agent {agent_id!r} is served on "
                "its Flavour chain, which advertises no control endpoint"
            )
        from mas.ctl.executor.mas_session import open_single_agent_chains
        from mas.ctl.executor.stacks import ChainStartError
        from mas.ctl.hooks import HookError, lifecycle_session
        from mas.ctl.run_record import record_run_start
        from mas.ctl.session.control_dir import default_control_dir

        instance = recorder = peer_handles = None
        try:
            with stop_on_signals() if on_chain else nullcontext() as stopped:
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
                record_run_start(
                    manifest=session.local_manifest, overlays=session.overlays, instances={agent_id: instance}
                )
                recorder = setup_observability(
                    instance,
                    obs_config,
                    base_dir=session.manifest_dir or session.original_cwd,
                )
                # the peers this agent's own spec declares, reached the way the Flavour binds them
                peer_handles = open_single_agent_chains(
                    instance,
                    agent_id,
                    infra,
                    manifest=manifest,
                    manifest_dir=Path(session.manifest_dir) if session.manifest_dir else None,
                )
                if on_chain:
                    stopped.wait()  # the chain listener opened above serves the agent
                    return
                expose_agent(
                    instance,
                    manifest,
                    endpoint,
                    blocking=True,
                    control_dir=None if no_control else (control_dir or default_control_dir()),
                    infra=infra,
                    lifecycle=lifecycle_session(infra, manifests={agent_id: manifest}, agent_ids=[agent_id]),
                    agent_id=agent_id,
                )
        except (ChainStartError, HookError) as exc:
            raise click.ClickException(str(exc)) from exc
        finally:
            if peer_handles is not None:
                peer_handles.close()
            if recorder is not None:
                recorder.close()
            if on_chain and instance is not None:
                instance.stop()


@contextmanager
def stop_on_signals() -> Iterator[threading.Event]:
    """An event that SIGINT or SIGTERM sets, for the block; the old handlers come back after.

    Installed before anything starts, so a signal during start-up ends the serve cleanly once the
    start finishes. Signal handlers can only be set from the main thread (``ValueError`` elsewhere).
    A chain that dies on its own does not end the wait.
    """
    stop = threading.Event()
    sigs = (signal.SIGINT, signal.SIGTERM)
    old = [signal.signal(sig, lambda *_: stop.set()) for sig in sigs]
    try:
        yield stop
    finally:
        for sig, handler in zip(sigs, old, strict=True):
            signal.signal(sig, handler)


def _serve_with_loop(
    manifest, endpoint, *, session, flavour_spec, obs_config, replaced, infra=None, agent_id=""
) -> None:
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
    from mas.ctl.hooks import HookError, lifecycle_session

    try:
        expose_agent(
            None,
            manifest,
            endpoint,
            blocking=True,
            loop=host.loop,
            lifecycle=lifecycle_session(infra, manifests={agent_id: manifest}, agent_ids=[agent_id]),
            agent_id=agent_id,
        )
    except HookError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        host.close()
