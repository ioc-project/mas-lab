#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The flags every command that runs agents takes the same way.

``chat``, ``tui``, ``serve`` and ``run-mas`` build their agents from the same inputs, so the flags that name those
inputs are declared once, here. A command adds only what is its own.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import click
from mas.ctl.cli.bind_flags import bind_option, connect_option, control_option, events_sink_option

overlay_option = click.option("-o", "--overlay", "overlays", multiple=True, type=click.Path())
override_option = click.option(
    "--override",
    "overrides",
    multiple=True,
    metavar="PATH=VALUE",
    help="Schema-validated overlay override (repeatable; applied last).",
)
flavour_option = click.option(
    "--flavour",
    default=None,
    help="Flavour: bundled name local, prod or prod-hardened, or a Flavour YAML path. Omitted: local.",
)
single_turn_option = click.option("--single-turn", is_flag=True, help="Exit after the first agent reply")
no_validate_option = click.option("--no-validate", is_flag=True, help="Skip schema validation")


def session_inputs(fn: Callable) -> Callable:
    """``-o/--overlay``, ``--override``, ``--connect``, ``--bind``, ``--control`` and ``--events-sink``."""
    for option in (events_sink_option, control_option, bind_option, connect_option, override_option, overlay_option):
        fn = option(fn)
    return fn


def session_configs(session: Any, overrides: Sequence[str]) -> tuple[Any, Any]:
    """The workspace config (with the CLI overrides applied) and the user config of a session, after its ``.env``."""
    from mas.ctl.env import load_dotenv
    from mas.ctl.workspace.config import UserConfig

    load_dotenv(cwd=session.original_cwd, manifest_dir=session.manifest_dir)
    return workspace_config(session, overrides), UserConfig.load()


def workspace_config(session: Any, overrides: Sequence[str]) -> Any:
    """The workspace config of a session with the CLI overrides applied."""
    from mas.ctl.workspace.config import WorkspaceConfig

    return WorkspaceConfig.load(session.manifest_dir or session.original_cwd).with_cli_overrides(overrides)


def session_search_dirs(session: Any) -> list[Any]:
    """Where a Flavour name or path is looked up: the launch folder, then the manifest's."""
    return [session.original_cwd, session.manifest_dir] if session.manifest_dir else [session.original_cwd]


def resolve_flavour_or_exit(
    flavour: str | None,
    *,
    overrides: Sequence[str],
    controls: Sequence[str],
    event_sinks: Sequence[str],
    search_dirs: Sequence[Any],
) -> Any:
    """The Flavour spec of a session; a bad Flavour prints ``error: ...`` and exits with code 2."""
    from mas.ctl.session.flavour import FlavourError, resolve_session_flavour

    try:
        return resolve_session_flavour(
            flavour, overrides=overrides, controls=controls, event_sinks=event_sinks, search_dirs=list(search_dirs)
        )
    except FlavourError as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(2) from None
