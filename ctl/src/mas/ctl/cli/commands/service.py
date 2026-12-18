#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl service``: what a run's services left behind, and how to stop it."""

from __future__ import annotations

from pathlib import Path

import click

_OUTPUT = click.argument("output_dir", type=click.Path(exists=True, file_okay=False, path_type=Path), default=".")


def _roots(output_dir: Path) -> tuple[Path, tuple[Path, ...]]:
    return output_dir / ".environment" / "fixtures", (output_dir / ".services",)


@click.group("service")
def service_group() -> None:
    """Services a run started: list them, stop leftovers of a crashed run."""


@service_group.command("list")
@_OUTPUT
def list_cmd(output_dir: Path) -> None:
    """List the services recorded under a run's output folder (default: here).

    A service is running when its process is alive, or, for a compose project, when its owner is. ``owner`` is the
    run that started it: while that run lives, its services are not leftovers::

        mas-ctl service list results/my-experiment
    """
    from mas.ctl.service.pidfiles import owner_running, records_under
    from mas.ctl.service.procs import pid_alive

    root, legacy = _roots(output_dir)
    rows = [(path, record) for path, record in records_under(root, legacy) if record is not None]
    if not rows:
        click.echo("no service recorded")
        return
    for path, record in rows:
        if record.kind == "compose":
            what = f"compose project {record.project}"
        else:
            what = f"pid {record.pid} " + ("running" if pid_alive(record.pid) else "gone")
        owner = (
            "" if not record.owner else f", owner {record.owner} " + ("running" if owner_running(record) else "gone")
        )
        click.echo(f"{record.name}: {what}{owner} ({path.relative_to(output_dir)})")


@service_group.command("reap")
@_OUTPUT
@click.option("--force", is_flag=True, help="Also stop services whose run is still going.")
@click.argument("names", nargs=-1)
def reap_cmd(output_dir: Path, force: bool, names: tuple[str, ...]) -> None:
    """Stop the services an earlier run left behind (all of them, or only NAMES).

    A crashed or killed run cannot stop its services. The next batch does this by itself at its start; run it
    by hand to clean up without starting one::

        mas-ctl service reap results/my-experiment
        mas-ctl service reap results/my-experiment --force fake-model
    """
    from mas.ctl.service.pidfiles import reap_leftovers

    root, legacy = _roots(output_dir)
    reaped = reap_leftovers(root, legacy_roots=legacy, force=force, names=names or None)
    click.echo("stopped: " + ", ".join(reaped) if reaped else "nothing to stop")
