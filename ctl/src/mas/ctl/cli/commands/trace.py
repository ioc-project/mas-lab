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
    from mas.runtime.trace_io import follow_trace, open_trace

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
