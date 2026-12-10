#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab benchmark freeze`` / ``unfreeze`` commands."""

from __future__ import annotations

from pathlib import Path

import click

_RESULTS = click.argument("results_dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
_CACHE = click.option(
    "--trace-cache",
    "trace_cache_dir",
    type=Path,
    default=None,
    help="Trace-cache directory of the runs (default: MAS_TRACE_CACHE, then $XDG_CACHE_HOME/mas/traces).",
)
_DRY = click.option("--dry-run", is_flag=True, default=False, help="List the runs without changing anything.")


def _cache(trace_cache_dir: Path | None) -> Path:
    from mas.lab.benchmark.cache.trace_store import get_trace_cache_dir

    return get_trace_cache_dir(explicit=trace_cache_dir)


@click.command("freeze")
@_RESULTS
@_CACHE
@_DRY
def freeze_cmd(results_dir: Path, trace_cache_dir: Path | None, dry_run: bool) -> None:
    """Freeze the runs of RESULTS_DIR: they are kept as the good ones.

    The ref of each run folder whose run finished ok, in its run-cache entry, becomes a frozen ref.
    `benchmark run` then keeps a frozen run as a hit, even with --force or a changed run hash, and
    never re-executes, overwrites or cleans it. RESULTS_DIR is a results folder, a scenario, an
    item or a single run folder.
    """
    from mas.lab.benchmark.cache.refs import entry_is_complete, entry_of, freeze, is_frozen, run_dirs

    cache = _cache(trace_cache_dir)
    frozen = 0
    for run_dir in run_dirs(results_dir):
        rel = run_dir.relative_to(results_dir) if run_dir != results_dir else Path(run_dir.name)
        if dry_run:
            ready = is_frozen(run_dir, cache) or entry_is_complete(entry_of(run_dir, cache))
            click.echo(f"{rel}: {'would freeze' if ready else 'no complete run-cache entry'}")
            continue
        outcome = freeze(run_dir, cache)
        frozen += outcome == "frozen"
        click.echo(f"{rel}: {outcome}")
    if not dry_run:
        click.echo(f"{frozen} run(s) frozen")


@click.command("unfreeze")
@_RESULTS
@_CACHE
@_DRY
def unfreeze_cmd(results_dir: Path, trace_cache_dir: Path | None, dry_run: bool) -> None:
    """Unfreeze the runs of RESULTS_DIR: `benchmark run` may run, overwrite or clean them again.

    Each frozen ref becomes a plain ref of its run-cache entry.
    """
    from mas.lab.benchmark.cache.refs import is_frozen, run_dirs, unfreeze

    cache = _cache(trace_cache_dir)
    count = 0
    for run_dir in run_dirs(results_dir):
        if not is_frozen(run_dir, cache):
            continue
        count += 1
        rel = run_dir.relative_to(results_dir) if run_dir != results_dir else Path(run_dir.name)
        click.echo(f"{rel}: {'would unfreeze' if dry_run else 'unfrozen'}")
        if not dry_run:
            unfreeze(run_dir, cache)
    click.echo(f"{count} run(s) {'frozen' if dry_run else 'unfrozen'}")
