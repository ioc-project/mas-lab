#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Detect and remove stale benchmark output from prior experiment definitions."""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

_RESERVED_OUTPUT_NAMES = frozenset({".cache", "_repro", "metadata.yaml", "results.csv", "state.json"})


@dataclass
class StaleCleanReport:
    """Summary of stale benchmark output handling."""

    stale_scenario_dirs: list[Path] = field(default_factory=list)
    removed_scenario_dirs: list[Path] = field(default_factory=list)
    removed_trace_cache_hashes: list[str] = field(default_factory=list)
    dry_run: bool = False


@dataclass(frozen=True)
class BenchmarkCleanSettings:
    """Workspace defaults for stale benchmark cleanup."""

    clean_stale_outputs: bool = False
    clean_stale_trace_cache: bool = True


def load_benchmark_clean_settings(
    workspace_root: Path | None = None,
) -> BenchmarkCleanSettings:
    """Read ``mas_lab.benchmark.clean_stale_*`` from workspace ``config.yaml``."""
    try:
        from mas.lab.workspace import WorkspaceConfig

        ws = WorkspaceConfig.load(workspace_root or Path.cwd())
        if not ws.found:
            return BenchmarkCleanSettings()
        bench = (ws._data.get("mas_lab") or {}).get("benchmark") or {}
        return BenchmarkCleanSettings(
            clean_stale_outputs=bool(bench.get("clean_stale_outputs", False)),
            clean_stale_trace_cache=bool(bench.get("clean_stale_trace_cache", True)),
        )
    except Exception:
        logger.debug("benchmark clean settings unavailable", exc_info=True)
        return BenchmarkCleanSettings()


def is_scenario_output_dir(path: Path) -> bool:
    """Return True when *path* looks like ``<scenario>/item*/`` output."""
    return path.is_dir() and any(path.glob("item*"))


def find_stale_scenario_dirs(
    output_dir: Path,
    active_scenario_ids: Iterable[str],
) -> list[Path]:
    """Scenario folders under *output_dir* that are absent from the experiment YAML.

    A folder that holds a frozen run is never stale: frozen runs are kept.
    """
    from mas.lab.benchmark.cache.refs import holds_frozen

    active = set(active_scenario_ids)
    stale: list[Path] = []
    if not output_dir.is_dir():
        return stale
    for child in sorted(output_dir.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if child.name in _RESERVED_OUTPUT_NAMES:
            continue
        if child.name in active:
            continue
        if is_scenario_output_dir(child) and not holds_frozen(child):
            stale.append(child)
    return stale


def clean_stale_scenarios(
    output_dir: Path,
    active_scenario_ids: Iterable[str],
    *,
    experiment_yaml: Path,
    trace_cache_dir: Optional[Path] = None,
    clean_trace_cache: bool = True,
    dry_run: bool = False,
) -> StaleCleanReport:
    """Remove scenario output dirs no longer declared in the experiment YAML.

    With *clean_trace_cache*, a run-cache entry goes too once none of its refs is left.
    """
    from mas.lab.benchmark.cache.refs import remove_runs, run_dirs
    from mas.lab.benchmark.cli.common import _get_trace_cache_dir

    report = StaleCleanReport(dry_run=dry_run)
    report.stale_scenario_dirs = find_stale_scenario_dirs(output_dir, active_scenario_ids)
    if not report.stale_scenario_dirs:
        return report

    runs = [run_dir for sc_dir in report.stale_scenario_dirs for run_dir in run_dirs(sc_dir)]
    removed = remove_runs(runs, _get_trace_cache_dir(trace_cache_dir), entries=clean_trace_cache, dry_run=dry_run)
    report.removed_trace_cache_hashes = [entry.name for entry in removed]
    report.removed_scenario_dirs = list(report.stale_scenario_dirs)
    if dry_run:
        return report

    for sc_dir in report.stale_scenario_dirs:
        shutil.rmtree(sc_dir)

    csv_path = output_dir / "results.csv"
    if csv_path.is_file():
        csv_path.unlink()
    return report


def format_clean_command(
    experiment_yaml: Path,
    stale_dirs: list[Path],
    *,
    output_dir: Path | None = None,
) -> str:
    """Suggest a ``mas-lab benchmark clean`` invocation for *stale_dirs*."""
    parts = ["mas-lab", "benchmark", "clean", str(experiment_yaml)]
    for sc_dir in stale_dirs:
        parts.extend(["--scenario", sc_dir.name])
    if output_dir is not None:
        parts.extend(["-o", str(output_dir)])
    return " ".join(parts)


def maybe_handle_stale_outputs(
    output_dir: Path,
    active_scenario_ids: list[str],
    experiment_yaml: Path,
    *,
    clean_stale: bool | None = None,
    dry_run: bool = False,
    trace_cache_dir: Optional[Path] = None,
) -> StaleCleanReport | None:
    """Warn about or remove stale scenario folders before a benchmark run."""
    stale_dirs = find_stale_scenario_dirs(output_dir, active_scenario_ids)
    if not stale_dirs:
        return None

    settings = load_benchmark_clean_settings(experiment_yaml.parent)
    auto_clean = clean_stale if clean_stale is not None else settings.clean_stale_outputs
    clean_trace_cache = settings.clean_stale_trace_cache

    names = ", ".join(d.name for d in stale_dirs)
    if dry_run:
        report = clean_stale_scenarios(
            output_dir,
            active_scenario_ids,
            experiment_yaml=experiment_yaml,
            trace_cache_dir=trace_cache_dir,
            clean_trace_cache=clean_trace_cache,
            dry_run=True,
        )
        print(f"\nStale benchmark output ({len(stale_dirs)} scenario dir(s)): {names}")
        print(f"  Would remove: {', '.join(d.name for d in stale_dirs)}")
        if report.removed_trace_cache_hashes:
            print("  Would prune trace-cache entries: " + ", ".join(report.removed_trace_cache_hashes))
        print("\nRe-run without --dry-run and with --clean-stale to remove automatically, or run:")
        print(f"  {format_clean_command(experiment_yaml, stale_dirs, output_dir=output_dir)}")
        return report

    if auto_clean:
        report = clean_stale_scenarios(
            output_dir,
            active_scenario_ids,
            experiment_yaml=experiment_yaml,
            trace_cache_dir=trace_cache_dir,
            clean_trace_cache=clean_trace_cache,
            dry_run=False,
        )
        print(f"Removed stale benchmark output ({len(report.removed_scenario_dirs)} scenario dir(s)): {names}")
        if report.removed_trace_cache_hashes:
            print("Pruned unreferenced trace-cache entries: " + ", ".join(report.removed_trace_cache_hashes))
        return report

    print(f"\n⚠ Stale benchmark output detected ({len(stale_dirs)} scenario dir(s) not in experiment YAML): {names}")
    print("  Remove manually, re-run with --clean-stale, or enable in config.yaml:")
    print("    mas_lab.benchmark.clean_stale_outputs: true")
    print(f"  {format_clean_command(experiment_yaml, stale_dirs, output_dir=output_dir)}")
    return StaleCleanReport(stale_scenario_dirs=stale_dirs)
