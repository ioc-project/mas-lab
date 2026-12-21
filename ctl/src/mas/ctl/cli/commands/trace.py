#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl trace``: read stored trace files."""

from __future__ import annotations

import sys
from pathlib import Path

import click


@click.group("trace")
def trace_group() -> None:
    """Trace files: dump one as plain JSONL (to grep it)."""


@trace_group.command("dump")
@click.argument("path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("-o", "--output", type=click.Path(path_type=Path), default=None, help="Write here instead of stdout.")
@click.option("-f", "--follow", is_flag=True, help="Keep reading while a run still writes the file (stop with Ctrl-C).")
@click.option("--from-now", is_flag=True, help="With --follow: skip what is already in the file.")
def dump_cmd(path: Path, output: Path | None, follow: bool, from_now: bool) -> None:
    """Print a trace file as the plain JSONL that was written.

    A stored trace is zstd and writes each large value once. This decompresses it and
    puts every value back, so the output can be piped to grep or jq, and nothing is
    kept on disk::

        mas-ctl trace dump run/traces/events.jsonl | grep '"kind": "tool_call_end"'
    """
    from mas.library.standard.lib.observability.trace_io import follow_trace, open_trace

    out = output.open("w", encoding="utf-8") if output else sys.stdout
    try:
        if follow:
            for line in follow_trace(path, from_start=not from_now):
                out.write(line)
                out.flush()
        else:
            with open_trace(path) as lines:
                for line in lines:
                    out.write(line)
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:  # grep -q / head closed the pipe
        sys.stdout = None  # type: ignore[assignment]
    finally:
        if output:
            out.close()


@trace_group.command("judge")
@click.argument("path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--machine",
    default="dp_scheduler",
    show_default=True,
    help="A built-in machine name, or the path of a machine/v1 file.",
)
@click.option(
    "--map",
    "mapping",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="For a run of another harness (no machine_step events): which events are inputs and outputs of the table.",
)
@click.option("--sha256", default="", help="The digest the table must have (refuse any other).")
@click.option("--force", is_flag=True, help="Judge a run that loaded another version of the table, and say so.")
def judge_cmd(path: Path, machine: str, mapping: Path | None, sha256: str, force: bool) -> None:
    """Say whether a run is one the table allows (offline; it reads the trace and runs nothing).

    Exit 0 when consistent, 1 when not (the first line that breaks the table is named), 2 when the run cannot be
    judged. ::

        mas-ctl trace judge run/traces/events.jsonl --machine dp_scheduler
    """
    from mas.library.standard.lib.observability.trace_io import open_trace
    from mas.runtime.machines import spec
    from mas.runtime.machines.judge import judge, read_events
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    table = spec.load_file(machine) if Path(machine).is_file() else spec.load(machine)
    rules = safe_yaml_load(mapping.read_text(encoding="utf-8")) if mapping else None
    with open_trace(path) as lines:
        events = read_events(lines)
    verdict = judge(events, table, mapping=rules, sha256=sha256, force=force)
    click.echo(str(verdict))
    raise SystemExit(0 if verdict.ok else 2 if verdict.state == "cannot_judge" else 1)
