#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

"""Benchmark cache clean command."""

from __future__ import annotations

import logging
from pathlib import Path

from mas.lab.benchmark.cli.common import _get_trace_cache_dir

logger = logging.getLogger(__name__)


def clean_command(args) -> int:
    """Delete cached runs for selected scenarios so they are re-executed on the next run.

    What gets deleted
    -----------------
    For each matched scenario directory under ``<output_dir>/<scenario>/``:

    * All ``item*/r*`` run directories (``run_info.json``, ``metrics.json``,
      symlinked ``traces/``, ``.run_ref``) are removed, except frozen ones.
    * Each run-cache entry (``trace_cache()/<hash>/``) left with no live ref
      is removed, unless ``--keep-traces`` is given.

    After the run dirs are gone, the next ``mas-lab benchmark run`` will
    re-execute those scenarios from scratch and overwrite ``results.csv``.

    Examples
    --------
    # Wipe only the ToT scenario from the design-patterns experiment
    mas-lab benchmark clean labs/design-space.lab/01-design-patterns/experiment.yaml \\
        --scenario pattern-tree-of-thoughts

    # Dry-run: see what would be removed without touching anything
    mas-lab benchmark clean labs/design-space.lab/01-design-patterns/experiment.yaml \\
        --scenario pattern-tree-of-thoughts --dry-run

    # Wipe ALL scenarios (full reset, keeps experiment dir)
    mas-lab benchmark clean labs/design-space.lab/01-design-patterns/experiment.yaml
    """
    experiment_yaml = Path(args.experiment_yaml).resolve()
    dry_run: bool = args.dry_run
    keep_traces: bool = args.keep_traces
    scenario_filter: list[str] | None = args.scenarios  # None → clean all

    # ------------------------------------------------------------------
    # Resolve experiment output directory
    # ------------------------------------------------------------------
    output_dir_override: Path | None = getattr(args, "output_dir", None)

    if output_dir_override is not None:
        output_dir = Path(output_dir_override).expanduser().resolve()
    elif str(experiment_yaml) == str(Path("-").resolve()):
        print("✗ EXPERIMENT_YAML is '-' but --output-dir was not provided.")
        return 1
    else:
        try:
            from mas.lab.lab.config import MASExperimentConfig

            exp = MASExperimentConfig.from_yaml(experiment_yaml)
            output_dir = exp.output_dir
        except Exception as exc:
            print(f"✗ Cannot load experiment YAML: {exc}")
            return 1

    if not output_dir.exists():
        print(f"Output directory does not exist — nothing to clean: {output_dir}")
        return 0

    # ------------------------------------------------------------------
    # Enumerate scenario dirs to clean
    # ------------------------------------------------------------------
    if scenario_filter:
        scenario_dirs = []
        for sc_id in scenario_filter:
            d = output_dir / sc_id
            if not d.exists():
                print(f"  ⚠ Scenario dir not found (already clean?): {d}")
            else:
                scenario_dirs.append(d)
    else:
        # All subdirectories that look like scenario dirs (contain item* children)
        scenario_dirs = [d for d in sorted(output_dir.iterdir()) if d.is_dir() and any(d.glob("item*"))]

    if not scenario_dirs:
        print("Nothing to clean.")
        return 0

    from mas.lab.benchmark.cache.refs import entry_of, is_frozen, remove_runs

    tc_root = _get_trace_cache_dir()
    runs: list[Path] = []

    for sc_dir in scenario_dirs:
        print(f"\nScenario: {sc_dir.name}  ({sc_dir})")
        for run_dir in sorted(p for p in sc_dir.glob("item*/r*") if p.is_dir()):
            if is_frozen(run_dir, tc_root):
                print(f"  {run_dir.relative_to(output_dir)}  frozen, kept (mas-lab benchmark unfreeze to clean it)")
                continue
            entry = entry_of(run_dir, tc_root)
            print(f"  {run_dir.relative_to(output_dir)}  hash={entry.name if entry else '(none)'}")
            runs.append(run_dir)

    # An entry goes with the last of its refs (run folders here or in any other results folder).
    removed = remove_runs(runs, tc_root, entries=not keep_traces, dry_run=dry_run)
    for entry in removed:
        print(f"    trace-cache: {entry}")
    total_runs, total_tc_entries = len(runs), len(removed)
    if not dry_run:
        for sc_dir in scenario_dirs:
            for item_dir in sorted(sc_dir.glob("item*")):
                if item_dir.is_dir() and not any(item_dir.iterdir()):
                    item_dir.rmdir()

    # results.csv is stale once runs are gone — remove it so it gets regenerated
    csv_path = output_dir / "results.csv"
    if csv_path.exists() and not dry_run and not keep_traces:
        print(f"\nRemoving stale results.csv: {csv_path}")
        csv_path.unlink()

    action = "Would delete" if dry_run else "Deleted"
    print(
        f"\n{'[DRY-RUN] ' if dry_run else ''}"
        f"{action} {total_runs} run dir(s) across {len(scenario_dirs)} scenario(s)"
        + (f", {total_tc_entries} trace-cache entr(ies)" if not keep_traces else "")
    )
    return 0
