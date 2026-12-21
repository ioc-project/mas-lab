#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab trace``: work on trace files that are already on disk."""

from __future__ import annotations

from pathlib import Path

import click
from mas.ctl.cli.commands.trace import dump_cmd  # one reader for both CLIs


@click.group("trace")
def trace_group() -> None:
    """Trace files on disk."""


@click.command("compress")
@click.argument("paths", nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--level", type=int, default=3, show_default=True, help="zstd level.")
@click.option("--dry-run", is_flag=True, help="Compress to a temporary file, report the saving, change nothing.")
@click.option(
    "--min-age",
    type=float,
    default=120.0,
    show_default=True,
    help="Skip files written to in the last N seconds (a run may still be writing them).",
)
@click.option("-v", "--verbose", is_flag=True, help="Print every file.")
def compress_cmd(paths: tuple[Path, ...], level: int, dry_run: bool, min_age: float, verbose: bool) -> None:
    """Compress events.jsonl files under PATH, in place.

    Works one file at a time: the compressed copy is written next to the file, read
    back and compared with it, and only then replaces it. The file keeps its name.
    Files that are already compressed are skipped, so it is safe to run again
    or to stop it and start it again.
    """
    from mas.library.standard.lib.observability.trace_compress import compress_tree

    def note(path: Path, what: str) -> None:
        if verbose or what.startswith("left"):
            click.echo(f"{path}: {what}")

    total_before = total_after = files = 0
    for root in paths:
        report = compress_tree(root, level=level, dry_run=dry_run, min_age=min_age, on_file=note)
        files += report.compressed
        total_before += report.bytes_before
        total_after += report.bytes_after
        for why, count in sorted(report.skipped.items()):
            click.echo(f"{root}: skipped {count} ({why})")
    verb = "would compress" if dry_run else "compressed"
    click.echo(
        f"{verb} {files} files: {total_before / 1e6:.1f} MB -> {total_after / 1e6:.1f} MB, "
        f"saved {(total_before - total_after) / 1e6:.1f} MB"
    )


trace_group.add_command(compress_cmd)
trace_group.add_command(dump_cmd)

__all__ = ["trace_group"]
