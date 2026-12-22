#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The Flavour's ``bind`` for a one-agent command (``chat``, ``tui``): apply it, open the chain, close it.

Both commands bind the same way and link their agent the same way; a bad bind or a
chain that cannot start is one ``error:`` line and exit status 1.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import click
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.executor.mas_session import open_single_agent_chains, standalone_peer_ids
from mas.ctl.executor.stacks import ChainHandles, ChainStartError
from mas.ctl.infra.bind import BindError, bind_session
from mas.ctl.session.flavour_control import (
    ControlError,
    apply_flavour_controls,
    apply_session_overlays,
    attach_controls,
)
from mas.ctl.session.manifest_config import require_agent_id_from_manifest


def bind_or_exit(
    resolved: ResolvedInfra | None,
    flavour_spec: dict[str, Any] | None,
    *,
    agent_id: str,
    manifest: dict[str, Any] | None = None,
) -> ResolvedInfra:
    """``resolved`` with the Flavour applied to the agent and to the peers its own spec declares.

    A bad ``bind`` exits with one line.
    """
    try:
        peers = standalone_peer_ids(manifest, agent_id)
        return bind_session(resolved, flavour_spec, agent_ids=[agent_id, *peers])
    except (BindError, ControlError) as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(1) from None


def apply_controls_or_exit(
    agent_data: dict[str, Any],
    flavour_spec: dict[str, Any] | None,
    *,
    overlays: tuple[str, ...],
    manifest_dir: Path | None,
    extra_rows: Callable[[], list[Any]] | None = None,
) -> tuple[dict[str, Any], str]:
    """The agent with the Flavour's controls applied, and its id.

    Controls attach before anything reads the agent's governance (HITL mode, session flags). A control
    that cannot be attached or applied is one ``error:`` line and exit status 1.
    """
    try:
        apply_session_overlays(flavour_spec, overlays)
        if extra_rows is not None:
            attach_controls(flavour_spec, extra_rows())
        controlled_id = require_agent_id_from_manifest(agent_data)
        agent_data = apply_flavour_controls(
            agent_data,
            flavour_spec,
            agent_id=controlled_id,
            entry_id=controlled_id,
            search_dirs=[manifest_dir] if manifest_dir else (),
        )
    except ControlError as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(1) from None
    return agent_data, controlled_id


def bind_and_observe(
    resolved: ResolvedInfra | None,
    flavour_spec: dict[str, Any] | None,
    agent_data: dict[str, Any],
    *,
    manifest_dir: Path | None,
    **events: Any,
) -> tuple[str, ResolvedInfra, dict[str, Any], Any]:
    """Bind the Flavour, fill the agent's defaults and resolve its observability: ``(agent_id, infra, agent, obs)``.

    ``events`` are the transport options of the command, passed to ``resolve_observability_config``.
    """
    from mas.ctl.cli.obs_flags import resolve_observability_config
    from mas.ctl.compile import fill_agent_defaults

    agent_id = require_agent_id_from_manifest(agent_data)
    resolved = bind_or_exit(resolved, flavour_spec, agent_id=agent_id, manifest=agent_data)
    agent_data = fill_agent_defaults(agent_data, manifest_dir=manifest_dir, resolved_infra=resolved)
    obs_cfg = resolve_observability_config(
        agent_id=agent_id,
        manifest=agent_data,
        flavour_spec=flavour_spec,
        resolved_infra=resolved,
        entry_id=agent_id,
        **events,
    )
    return agent_id, resolved, agent_data, obs_cfg


@contextmanager
def single_agent_chains(
    instance: Any,
    agent_id: str,
    resolved: ResolvedInfra | None,
    *,
    display: Any = None,
    verbose: int = 0,
    manifest: dict[str, Any] | None = None,
    manifest_dir: Path | None = None,
) -> Iterator[ChainHandles]:
    """Link ``agent_id`` and its declared peers on the Flavour's chains for the block, and close them after."""
    try:
        chains = open_single_agent_chains(
            instance, agent_id, resolved, display=display, verbose=verbose, manifest=manifest, manifest_dir=manifest_dir
        )
    except ChainStartError as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(1) from None
    try:
        yield chains
    finally:
        chains.close()
