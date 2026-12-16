#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared CLI observability overrides.

``--events*`` is a shortcut on the agent or MAS, not a Flavour overlay.
``--no-events`` and ``--events-format`` ``native`` / ``otel`` / ``both``
replace the plugin set. ``--events-stdout`` and ``--events-file`` add native
when it is not selected; they do not replace a plugin. ``bind.events`` adds a
sink and keeps native unless a Control named the observability list (including
``[]``) or leftover agent observability named plugins.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import click
from mas.ctl.adapters.obs.config import ObservabilityConfig
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.run_record import active_run, keeping_run
from mas.ctl.session.manifest_config import observability_config_from_manifest


def run_dir_option(fn: Callable) -> Callable:
    """``--run-dir DIR`` for a command that runs agents: keep the run in a folder (``mas.ctl.run_record``).

    One decorator for ``chat``, ``tui``, ``serve`` and ``run-mas``, so they take the flag and keep the record the same
    way. The command does not see it: the folder is the active run while the command runs,
    ``resolve_observability_config`` puts the events in it and ``record_run_start`` writes ``run.json``.
    ``result.json`` is written when the command exits, with its exit code."""

    @functools.wraps(fn)
    def wrapper(*args: Any, run_dir: str | None = None, no_run_dir: bool = False, **kwargs: Any) -> Any:
        with keeping_run(
            run_dir,
            off=no_run_dir,
            overrides=kwargs.get("overrides") or (),
            flavour=kwargs.get("flavour"),
            model=kwargs.get("model"),
            seed=kwargs.get("seed"),
        ):
            return fn(*args, **kwargs)

    wrapper = click.option(
        "--no-run-dir",
        "no_run_dir",
        is_flag=True,
        help="Keep no run folder for this run, even when mas_ctl.run_dir in config.yaml names one.",
    )(wrapper)
    return click.option(
        "--run-dir",
        "run_dir",
        default=None,
        type=click.Path(),
        help=(
            "Keep this run in a folder, as a lab run does: run.json (what ran, and the model data its cache markers "
            "were decided on) when the agents are built, traces/events.jsonl while it runs, result.json when it ends. "
            "The events go in the folder. Without it, config.yaml mas_ctl.run_dir may name a folder pattern."
        ),
    )(wrapper)


EVENTS_FLAGS_DOC = "docs/cli/observability.md"


def _deprecated(flag: str, use: str, *, unset: tuple = (None, False, ())) -> Callable:
    """A click callback: the flag still works, and a warning on stderr names what replaces it."""

    def warn(ctx: click.Context, param: click.Parameter, value: Any) -> Any:
        if value not in unset:
            click.echo(f"warning: {flag} is deprecated; {use} ({EVENTS_FLAGS_DOC})", err=True)
        return value

    return warn


def observability_options(fn: Callable) -> Callable:
    """Optional CLI overrides for manifest-declared observability plugins, and ``--run-dir``."""
    fn = run_dir_option(fn)
    fn = click.option(
        "--events/--no-events",
        default=None,
        callback=_deprecated("--events/--no-events", "use --control native or --control off", unset=(None,)),
        help="Deprecated: use --control native or --control off. Turn recording on or off.",
    )(fn)
    fn = click.option(
        "--events-file",
        default=None,
        type=click.Path(),
        callback=_deprecated("--events-file", "use --run-dir DIR, the log is DIR/traces/events.jsonl"),
        help="Deprecated: use --run-dir. Write the native JSONL log here. Adds native if it is not selected.",
    )(fn)
    fn = click.option(
        "--events-stderr",
        "--events-stdout",
        "events_stdout",
        is_flag=True,
        default=False,
        callback=_deprecated("--events-stderr", "use --run-dir DIR and follow DIR/traces/events.jsonl"),
        help="Deprecated: use --run-dir and follow its events file. Also stream native JSONL on stderr. "
        "--events-stdout is a legacy alias.",
    )(fn)
    fn = click.option(
        "--events-format",
        default=None,
        type=click.Choice(["native", "boundary", "both", "otel"], case_sensitive=False),
        callback=_deprecated("--events-format", "use --control native, otel or native-otel"),
        help="Deprecated: use --control native, otel or native-otel. native, otel, and both replace the plugin set.",
    )(fn)
    fn = click.option(
        "--transport-observability",
        "transport_observability",
        multiple=True,
        default=(),
        help="Protocol transport capture, e.g. a2a=off or a2a.sdk_spans=true. Repeatable.",
    )(fn)
    return fn


def resolve_observability_config(
    *,
    events: bool | None,
    events_file: str | None,
    events_stdout: bool,
    events_format: str | None,
    transport_observability: tuple[str, ...] = (),
    agent_id: str = "",
    mas_id: str = "",
    manifest: dict | None = None,
    deployment: dict | None = None,
    flavour_spec: dict | None = None,
    resolved_infra: ResolvedInfra | None = None,
    entry_id: str = "",
    groups: Mapping[str, Sequence[str]] | None = None,
) -> ObservabilityConfig:
    """Resolve the effective observability config.

    ``--events*`` is a shortcut on the agent or MAS. Leftover Flavour
    ``observability`` is unread. ``bind.events`` rows add the plugins they name
    and keep native unless a Control named the observability list (including
    ``[]``) or leftover agent observability named plugins.
    ``--events-file`` and ``--events-stdout`` add native when it is not selected. In a run kept with ``--run-dir`` the
    events file is ``traces/events.jsonl`` in that folder unless ``--events-file`` is given.
    """
    from mas.ctl.session.transport_obs import parse_cli_patches

    run = active_run()
    if run is not None and not events_file:
        events_file = str(run.events_file)  # inside the run folder, unless ``--events-file`` says otherwise
    cfg = observability_config_from_manifest(
        manifest,
        deployment=deployment,
        agent_id=agent_id,
        mas_id=mas_id,
        cli_events=events,
        cli_events_file=events_file,
        cli_events_stdout=events_stdout,
        cli_events_format=events_format,
        flavour_spec=flavour_spec,
        resolved_infra=resolved_infra,
        entry_id=entry_id,
        groups=groups,
    )
    patches = parse_cli_patches(transport_observability)
    if patches:
        from dataclasses import replace

        cfg = replace(cfg, transport_cli=patches)
    return cfg
