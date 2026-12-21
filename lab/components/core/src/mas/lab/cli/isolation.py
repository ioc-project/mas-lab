#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where a controller job runs: the one precedence every command that submits a job uses."""

from __future__ import annotations

from pathlib import Path

import click
from mas.runtime.spec.runtime_engine import ISOLATIONS


def resolve_isolation(
    cli: str | None,
    *,
    runtime_refs: list[str] | None = None,
    start: Path | None = None,
    overrides: tuple[str, ...] | list[str] = (),
) -> str:
    """``--isolation`` > ``isolation`` of the RuntimeEngine > ``thread``.

    The RuntimeEngine is the workspace ``runtime_refs`` (or ``MAS_RUNTIME_REFS``), then the inline ``runtime:``
    block of ``config.yaml`` (``--override workspace:runtime.isolation=process`` patches that block), then
    ``runtime_refs`` (the CLI). A lab with no RuntimeEngine runs in a thread, as it always did."""
    if cli is None:
        from mas.ctl.infra.resolve import resolve_runtime_engine
        from mas.ctl.workspace.config import WorkspaceConfig

        try:
            workspace = WorkspaceConfig.load(start).with_cli_overrides(overrides)
            value = resolve_runtime_engine(runtime_refs, anchor=start, workspace=workspace).get("isolation") or "thread"
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
    else:
        value = cli
    if value not in ISOLATIONS:
        raise click.ClickException(f"isolation must be 'thread' or 'process', not {value!r}")
    return value
