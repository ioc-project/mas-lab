#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

"""Benchmark engine — MAS experiments only; no CLI concerns."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class BenchmarkRunOptions:
    progress: bool = True
    overrides: list[str] = field(default_factory=list)
    resume: bool = False
    force: bool = False
    run: str | None = None
    dry_run: bool = False
    max_runs: int | None = None
    limit_scenarios: int | None = None
    scenario_id: str | None = None
    dataset_item: str | None = None
    plan_file: Path | None = None
    sample_scenarios: int | None = None
    single_run: bool = False
    output_dir: Path | None = None
    force_lock: bool = False
    flavour_name: str | None = None
    controls: list[str] = field(default_factory=list)
    infra_name: str | None = None
    trace_cache_dir: Path | None = None
    data_cache_dir: Path | None = None
    scheduler: str | None = None
    step_overrides: list = field(default_factory=list)
    pipeline_attachments: list = field(default_factory=list)
    experiment_overlays: list = field(default_factory=list)
    clean_stale: bool | None = None
    pipeline_engine: str | None = None
    fixture_env: dict[str, str] | None = None  # the CLI's environment, for fixture processes
    # What the demo UI bound for this run: ingest_url, ref, scenario_infra_refs, scenario_overlays.
    demo_ui: dict[str, Any] | None = None

    def load_kwargs(self) -> dict[str, Any]:
        """The options that decide which experiment is loaded and how many runs it plans."""
        return {
            "overrides": self.overrides,
            "max_runs": self.max_runs,
            "limit_scenarios": self.limit_scenarios,
            "scenario_id": self.scenario_id,
            "dataset_item": self.dataset_item,
            "plan_file": self.plan_file,
            "single_run": self.single_run,
            "flavour_name": self.flavour_name,
            "controls": self.controls,
            "infra_name": self.infra_name,
            "trace_cache_dir": self.trace_cache_dir,
            "step_overrides": self.step_overrides,
            "pipeline_attachments": self.pipeline_attachments,
            "experiment_overlays": self.experiment_overlays,
        }

    @classmethod
    def from_spec(cls, spec: dict[str, Any]) -> "BenchmarkRunOptions":
        """Construct from a controller wire dict (as produced by the CLI ``spec`` mapping)."""
        _path = lambda k: Path(spec[k]) if spec.get(k) else None  # noqa: E731
        return cls(
            progress=spec.get("progress", True),
            overrides=spec.get("overrides") or [],
            resume=spec.get("resume", False),
            force=spec.get("force", False),
            run=spec.get("run"),
            dry_run=spec.get("dry_run", False),
            max_runs=spec.get("max_runs"),
            limit_scenarios=spec.get("limit_scenarios"),
            scenario_id=spec.get("scenario_id"),
            dataset_item=spec.get("dataset_item"),
            plan_file=_path("plan_file"),
            sample_scenarios=spec.get("sample_scenarios"),
            single_run=spec.get("single_run", False),
            output_dir=_path("output_dir"),
            trace_cache_dir=_path("trace_cache_dir"),
            data_cache_dir=_path("data_cache_dir"),
            force_lock=spec.get("force_lock", False),
            flavour_name=spec.get("flavour_name"),
            controls=list(spec.get("controls") or []),
            infra_name=spec.get("infra_name"),
            scheduler=spec.get("plugin_override"),
            step_overrides=spec.get("step_overrides") or [],
            pipeline_attachments=spec.get("pipeline_attachments") or [],
            experiment_overlays=spec.get("experiment_overlays") or [],
            clean_stale=spec.get("clean_stale"),
            pipeline_engine=spec.get("pipeline_engine"),
            fixture_env=spec.get("fixture_env"),
            demo_ui=_demo_ui_from_spec(spec),
        )


def _demo_ui_from_spec(spec: dict[str, Any]) -> dict[str, Any] | None:
    out = {
        "ingest_url": spec.get("demo_ui_ingest_url"),
        "ref": spec.get("demo_ui_ref"),
        "scenario_infra_refs": spec.get("scenario_infra_refs"),
        "scenario_overlays": spec.get("scenario_overlays"),
        "llm_cache_path": spec.get("llm_cache_path"),
    }
    out = {k: v for k, v in out.items() if v}
    # [] means "ignore the process's MAS_INFRA_REFS"; absent means "leave it".
    if spec.get("workspace_infra_refs") is not None:
        out["workspace_infra_refs"] = [str(r) for r in spec["workspace_infra_refs"] if r]
    return out or None


def _is_mas_experiment_yaml(experiment_yaml: Path) -> bool:
    """Detect MAS experiment schema without loading full lab config."""
    try:
        from mas.runtime.spec.source import load_yaml_file

        data = load_yaml_file(experiment_yaml)
    except OSError:
        return False
    if not isinstance(data, dict):
        return False
    exp = data.get("experiment", data)
    if not isinstance(exp, dict):
        return False
    from mas.lab.lab.config.experiment_base import _is_mas_binding

    if _is_mas_binding(exp.get("application")):
        return True
    apps = exp.get("applications")
    if isinstance(apps, list) and apps:
        return True
    if exp.get("mas") is not None or data.get("mas") is not None:
        return True
    kind = str(data.get("kind", "") or exp.get("kind", "")).lower()
    return kind in {"mas-experiment", "mas.experiment"}


async def run_benchmark(
    experiment_yaml: Path,
    options: BenchmarkRunOptions | None = None,
) -> bool:
    opts = options or BenchmarkRunOptions()

    if not experiment_yaml.exists():
        logger.error("Experiment YAML not found: %s", experiment_yaml)
        return False

    if opts.run or opts.resume:
        from mas.lab.benchmark.schedule.resume import resume_mas_benchmark

        return await resume_mas_benchmark(
            experiment_yaml=experiment_yaml,
            run=opts.run,
            progress=opts.progress,
            force_lock=opts.force_lock,
        )

    if not _is_mas_experiment_yaml(experiment_yaml):
        logger.error(
            "Unsupported experiment schema in %s — declare experiment.application (see docs/manifests/experiment.md).",
            experiment_yaml,
        )
        return False

    logger.info("MAS experiment schema detected — routing to MAS benchmark runner")
    from mas.lab.benchmark.schedule.run_batch import run_mas_benchmark

    return await run_mas_benchmark(
        experiment_yaml=experiment_yaml,
        progress=opts.progress,
        overrides=opts.overrides,
        dry_run=opts.dry_run,
        max_runs=opts.max_runs,
        limit_scenarios=opts.limit_scenarios,
        scenario_id=opts.scenario_id,
        dataset_item=opts.dataset_item,
        plan_file=opts.plan_file,
        single_run=opts.single_run,
        flavour_name=opts.flavour_name,
        controls=opts.controls,
        infra_name=opts.infra_name,
        force=opts.force,
        trace_cache_dir=opts.trace_cache_dir,
        data_cache_dir=opts.data_cache_dir,
        output_dir=opts.output_dir,
        scheduler=opts.scheduler,
        step_overrides=opts.step_overrides,
        pipeline_attachments=opts.pipeline_attachments,
        experiment_overlays=opts.experiment_overlays,
        clean_stale=opts.clean_stale,
        pipeline_engine=opts.pipeline_engine,
        fixture_env=opts.fixture_env,
        demo_ui=opts.demo_ui,
    )


async def restart_mas_run(
    *,
    run_dir: Path,
    experiment_yaml: Path,
    run_id: str,
    progress: bool = True,
) -> bool:
    """Clear one run's traces and re-invoke the MAS batch loop."""
    import re

    match = re.match(r"^(.+)__item(.+)__r(\d+)$", run_id)
    if not match:
        raise ValueError(f"Invalid MAS run_id {run_id!r} — expected '{{{{scenario}}}}__item{{{{id}}}}__r{{{{n}}}}'")

    scenario_id, item_id, run_num = match.groups()
    from mas.lab.lab.config import MASExperimentConfig

    exp = MASExperimentConfig.from_yaml(experiment_yaml)
    sc_spec = exp.get_scenario(scenario_id)
    sc_dir = sc_spec.output_dir_name if sc_spec else scenario_id
    run_output_dir = run_dir / sc_dir / f"item{item_id}" / f"r{run_num}"

    from mas.lab.benchmark.cache.refs import empty_entry, entry_is_frozen, entry_of, is_frozen, remove_runs

    if is_frozen(run_output_dir):
        raise ValueError(f"run {run_id} is frozen: run `mas-lab benchmark unfreeze {run_output_dir}` first")
    # The run's cache entry is emptied too (its refs stay), or the batch would replay it instead of running again.
    entry = entry_of(run_output_dir)
    if entry is not None and entry.is_dir():
        if entry_is_frozen(entry):
            raise ValueError(f"run {run_id} uses run-cache entry {entry.name}, frozen by another results folder")
        empty_entry(entry)
    remove_runs([run_output_dir], entries=False)

    from mas.lab.benchmark.schedule.run_batch import run_mas_benchmark

    return await run_mas_benchmark(
        experiment_yaml=experiment_yaml,
        progress=progress,
        output_dir=run_dir,
        force=False,
    )
