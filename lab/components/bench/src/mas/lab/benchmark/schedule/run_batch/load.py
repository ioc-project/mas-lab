#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

"""Load and validate a MAS experiment for batch execution."""

from __future__ import annotations

import logging
import sys as _sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from mas.lab.benchmark.execution import parse_step_overrides
from mas.lab.benchmark.execution.pipeline_attach import merge_pipeline_attachments
from mas.lab.benchmark.schedule.pipeline_resolve import resolve_pipeline_specs
from mas.lab.paths import recorded_path

logger = logging.getLogger(__name__)
_ItemT = TypeVar("_ItemT")


@dataclass
class LoadedExperiment:
    """Configuration resolved from experiment YAML before execution."""

    exp: Any
    experiment_yaml: Path
    configs_dir: Optional[Path]
    scenario_ids: list[str]
    dataset_items: list
    pipeline_specs: list
    step_overrides_dict: dict
    flavour: Any
    flavour_name: str
    infra_name: Optional[str]
    n_runs: int
    trace_cache_dir: Optional[Path]
    controls: tuple[str, ...] = ()
    run_overrides: tuple[str, ...] = ()
    """``experiment.overrides`` then the CLI ``--override`` values aimed at ``.mas``, ``.agent`` or ``.infra``;
    every run of every scenario applies them, as ``mas-ctl run-mas --override`` does."""
    declared_scenario_ids: tuple[str, ...] = ()
    """Every scenario the experiment declares, before ``--scenario`` / limits narrow ``scenario_ids``."""
    runs_plan: Optional[dict] = None
    """A run-plan document (``--run-plan``): run only the runs it names."""


_RUN_OVERRIDE_ROOTS = frozenset({"mas", "agent", "infra"})


def _run_overrides(raw: dict, from_cli: list[str]) -> tuple[str, ...]:
    """The overrides every run applies: ``experiment.overrides``, then the CLI ones. Each is checked now."""
    from mas.runtime.spec.path_parser import parse_override

    body = raw.get("experiment") if isinstance(raw.get("experiment"), dict) else {}
    declared = body.get("overrides") or []
    if not isinstance(declared, list) or not all(isinstance(item, str) for item in declared):
        raise ValueError("experiment.overrides must be a list of PATH=VALUE strings")
    out = [*declared, *from_cli]
    for source in out:
        root = parse_override(source).path.root
        if root not in _RUN_OVERRIDE_ROOTS:
            raise ValueError(f"override {source!r}: a run override starts with .mas, .agent or .infra, not {root!r}")
    return tuple(out)


def load_experiment(
    experiment_yaml: Path,
    *,
    overrides: Optional[list[str]] = None,
    max_runs: Optional[int] = None,
    limit_scenarios: Optional[int] = None,
    scenario_id: Optional[str] = None,
    dataset_item: Optional[str] = None,
    plan_file: Optional[Path] = None,
    single_run: bool = False,
    flavour_name: Optional[str] = None,
    controls: Optional[list[str]] = None,
    infra_name: Optional[str] = None,
    trace_cache_dir: Optional[Path] = None,
    step_overrides: Optional[list] = None,
    pipeline_attachments: Optional[list] = None,
    experiment_overlays: Optional[list] = None,
) -> LoadedExperiment | None:
    """Load MASExperimentConfig and resolve scenarios, dataset, flavour."""
    try:
        from mas.lab.lab.config import MASExperimentConfig
    except ImportError as exc:
        logger.error(f"Cannot import MASExperimentConfig: {exc}")
        return None

    try:
        from mas.lab.manifests.validator import (
            ManifestValidationError,
            validate_manifest,
        )
        from mas.runtime.secrets import check_manifest
        from mas.runtime.spec.source import load_yaml_file

        raw = load_yaml_file(experiment_yaml)

        run_overrides_cli: list[str] = []
        if overrides:
            from mas.ctl.overrides import apply_cli_overrides, overrides_for_root
            from mas.runtime.spec.path_parser import parse_override

            on_experiment = overrides_for_root(tuple(overrides), "experiment")
            run_overrides_cli = [o for o in overrides if parse_override(o).path.root != "experiment"]
            raw = apply_cli_overrides(raw, on_experiment, root="experiment")

        if experiment_overlays:
            from mas.lab.benchmark.execution.experiment_overlay import (
                apply_experiment_overlays,
            )

            raw = apply_experiment_overlays(
                raw,
                [Path(p) for p in experiment_overlays],
                base_dir=experiment_yaml.parent,
            )

        if pipeline_attachments:
            raw = merge_pipeline_attachments(raw, pipeline_attachments)

        run_overrides = _run_overrides(raw, run_overrides_cli)
        check_manifest(raw, source=str(experiment_yaml))
        check_manifest(parse_step_overrides(step_overrides), source="--set")
        validate_manifest(
            raw,
            source=str(experiment_yaml),
            kind="experiment",
            base_dir=experiment_yaml.parent,
        )
    except ManifestValidationError as exc:
        logger.error("Experiment manifest validation failed: %s", exc)
        return None
    except Exception as exc:
        logger.error("Experiment manifest validation error: %s", exc)
        return None

    logger.info("Loading MAS experiment: %s", recorded_path(experiment_yaml))
    try:
        from mas.ctl.env import env_model_override

        exp = MASExperimentConfig.from_data(raw, experiment_yaml, model_override=env_model_override())
    except Exception as exc:
        logger.error(f"Failed to load MAS experiment: {exc}")
        return None

    from mas.lab.lab.config import discover_lab_context, inject_lab_libraries

    inject_lab_libraries(discover_lab_context(experiment_yaml))

    _lab_dir = str(experiment_yaml.parent)
    if _lab_dir not in _sys.path:
        _sys.path.insert(0, _lab_dir)

    try:
        from mas.lab.workspace import WorkspaceConfig as _WsCfg

        _ws_libs = _WsCfg.load(experiment_yaml.parent)
        if _ws_libs.found:
            for _lib_rel in _ws_libs._data.get("libraries") or []:
                _lib_abs = str((_ws_libs._path / _lib_rel).resolve())
                if _lib_abs not in _sys.path:
                    _sys.path.append(_lib_abs)
                    logger.debug("Library path added to sys.path: %s", _lib_abs)
    except Exception:
        logger.debug("suppressed", exc_info=True)

    _step_overrides_dict = parse_step_overrides(step_overrides)
    if _step_overrides_dict:
        logger.info("CLI step overrides: %s", _step_overrides_dict)

    logger.info(f"MAS Experiment: {exp.name}")
    logger.info(f"  Description: {exp.description}")

    trace_cache_dir = trace_cache_dir or getattr(exp, "trace_cache_dir", None)

    flavour_name = resolve_flavour_name(flavour_name, exp.default_flavour, experiment_yaml.parent)

    _flavour = None
    if flavour_name:
        try:
            from mas.lab.flavour.load import load_named_flavour

            _flavour, _fpath = load_named_flavour(flavour_name)
            logger.info(
                "Flavour: %s (mas.library.standard: %s)",
                _flavour.get("metadata", {}).get("name", flavour_name),
                recorded_path(_fpath),
            )
        except FileNotFoundError as _fe:
            logger.error("%s", _fe)
            return None
        except Exception as _fe:
            logger.warning("Failed to load flavour '%s': %s", flavour_name, _fe)

    if not infra_name:
        infra_name = getattr(exp, "default_infra", None) or None
    if infra_name:
        logger.info("Using infra bundle: %s", infra_name)

    configs_dir: Optional[Path]
    if exp.mas and exp.mas.configs_dir:
        configs_dir = exp.mas.configs_dir
    elif exp.mas and exp.mas.manifest:
        configs_dir = exp.mas.manifest.parent / "overlays"
    else:
        configs_dir = experiment_yaml.parent / "overlays"

    scenario_ids = exp.scenario_ids()
    if not scenario_ids:
        if not configs_dir.is_dir():
            logger.error(f"configs_dir not found: {configs_dir}")
            return None
        from mas.lab.lab.config import discover_scenario_stems

        scenario_ids = discover_scenario_stems(configs_dir)
        if not scenario_ids:
            logger.error(f"No scenarios found under {configs_dir}")
            return None
    elif not configs_dir.is_dir():
        logger.debug(f"configs_dir not found: {configs_dir} — no overlay files (scenarios explicitly declared)")
        configs_dir = None

    if exp.mas and exp.mas.manifest and exp.mas.manifest.is_file():
        from mas.lab.manifests.ref_checks import manifest_to_run

        try:  # one refusal before any service starts, not one per run
            manifest_to_run(exp.mas.manifest)
        except ValueError as exc:
            logger.error("%s", exc)
            return None

    _pipeline_specs = resolve_pipeline_specs(exp, experiment_yaml)
    try:
        from mas.lab.benchmark.pipeline.core import check_step_uses

        _undeclared = check_step_uses(_pipeline_specs, base_dir=experiment_yaml.parent)
    except ValueError as exc:  # a capability that does not exist is a mistake: refuse before any run starts
        logger.error("%s", exc)
        return None
    if _undeclared:
        logger.warning(
            "pipeline steps that do not declare the infra they use (uses): %s. They run, but the run cannot say "
            "whether they call a model.",
            ", ".join(_undeclared),
        )
    dataset_items = _view_dataset_items(
        _load_dataset_items(exp),
        dataset_filter=exp.dataset_filter,
        dataset_limit=exp.dataset_limit,
    )
    all_scenario_ids = list(scenario_ids)
    try:
        from mas.lab.benchmark.execution.plan import check_item_scenarios

        check_item_scenarios(scenario_ids, dataset_items)
        scenario_ids = _select_scenario_ids(scenario_ids, scenario_id)
        dataset_items = _select_dataset_items(dataset_items, dataset_item)
    except ValueError as exc:
        logger.error("%s", exc)
        return None

    dataset_items = _cross_checkpoint_axis(
        dataset_items,
        exp.checkpoints,
        explicit=exp.checkpoints_explicit,
    )

    runs_plan = None
    if plan_file is not None:
        from mas.lab.benchmark.execution.wire import read_plan

        try:
            runs_plan = read_plan(plan_file)
        except (OSError, ValueError) as exc:
            logger.error("--run-plan: %s", exc)
            return None

    n_runs = max_runs if max_runs is not None else getattr(exp, "n_runs", None)
    if n_runs is None:
        n_runs = exp.execution.n_runs if exp.execution else 1
    if single_run:
        limit_scenarios = 1
        n_runs = 1
        dataset_items = dataset_items[:1]
    if limit_scenarios is not None:
        scenario_ids = scenario_ids[:limit_scenarios]

    total = len(scenario_ids) * len(dataset_items) * n_runs
    logger.info(f"  Scenarios : {len(scenario_ids)}, items: {len(dataset_items)}, runs: {n_runs} = {total} total")

    return LoadedExperiment(
        exp=exp,
        experiment_yaml=experiment_yaml,
        configs_dir=configs_dir,
        scenario_ids=scenario_ids,
        dataset_items=dataset_items,
        pipeline_specs=_pipeline_specs,
        step_overrides_dict=_step_overrides_dict,
        flavour=_flavour,
        flavour_name=flavour_name,
        controls=tuple(controls or ()),
        run_overrides=run_overrides,
        declared_scenario_ids=tuple(all_scenario_ids),
        runs_plan=runs_plan,
        infra_name=infra_name,
        n_runs=n_runs,
        trace_cache_dir=trace_cache_dir,
    )


def _view_dataset_items(
    items: list,
    *,
    dataset_filter: dict | None = None,
    dataset_limit: int | None = None,
) -> list:
    """Filter then cap — cap is first N of the filtered list, not a reduced Dataset file."""
    viewed = list(items)
    if dataset_filter:
        before = len(viewed)
        # a list matches any of its values
        viewed = [
            item
            for item in viewed
            if all(item.get(k) in (v if isinstance(v, (list, tuple, set)) else [v]) for k, v in dataset_filter.items())
        ]
        logger.info("Dataset filter %s: %s → %s items", dataset_filter, before, len(viewed))
    if dataset_limit is not None and len(viewed) > dataset_limit:
        viewed = viewed[:dataset_limit]
        logger.info("Dataset limit: capped to %s items", dataset_limit)
    return viewed


def _select_scenario_ids(scenario_ids: list[str], scenario_id: str | None) -> list[str]:
    return _select_by_id(
        scenario_ids,
        scenario_id,
        label="Scenario",
        id_of=lambda value: value,
    )


def _select_dataset_items(items: list[dict], dataset_item: str | None) -> list[dict]:
    return _select_by_id(
        items,
        dataset_item,
        label="Dataset item",
        id_of=lambda item: item.get("id"),
    )


def _cross_checkpoint_axis(items: list[dict], checkpoints: list[Any], *, explicit: bool) -> list[dict]:
    """Cross a declared checkpoint axis without changing legacy item identities."""
    if not explicit or (len(checkpoints) == 1 and checkpoints[0].id == "none"):
        return items

    expanded: list[dict] = []
    for item in items:
        original_id = str(item.get("id", "item"))
        original_inputs = dict(item.get("inputs") or {})
        item_checkpoint = original_inputs.get("checkpoint")
        if item_checkpoint:
            logger.warning(
                "experiment.checkpoints axis overrides inputs.checkpoint for dataset item %s",
                original_id,
            )
        for checkpoint in checkpoints:
            expanded_item = dict(item)
            inputs = dict(original_inputs)
            checkpoint_settings = dict(inputs.get("checkpoint") or {})
            if checkpoint.id == "none":
                checkpoint_settings.pop("load", None)
            else:
                checkpoint_settings["load"] = str(checkpoint.path)
            if checkpoint_settings:
                inputs["checkpoint"] = checkpoint_settings
            else:
                inputs.pop("checkpoint", None)
            expanded_item["inputs"] = inputs
            expanded_item["source_item_id"] = original_id
            expanded_item["checkpoint_id"] = "" if checkpoint.id == "none" else checkpoint.id
            expanded_item["forked_from_checkpoint"] = str(checkpoint.path) if checkpoint.path else ""
            expanded_item["id"] = f"{original_id}--checkpoint-{checkpoint.id}"
            expanded.append(expanded_item)
    return expanded


def _select_by_id(
    items: list[_ItemT],
    selected_id: str | None,
    *,
    label: str,
    id_of: Callable[[_ItemT], object],
) -> list[_ItemT]:
    """Return the requested ID while keeping selector behavior consistent."""
    if selected_id is None:
        return items
    selected = [item for item in items if str(id_of(item)) == str(selected_id)]
    if not selected:
        raise ValueError(f"{label} ID not found: {selected_id}")
    return selected


def _load_dataset_items(exp: Any) -> list:
    if not exp.dataset:
        raise ValueError("experiment declares no dataset; set experiment.dataset.path")
    if not Path(exp.dataset).exists():
        raise FileNotFoundError(f"experiment dataset not found: {exp.dataset}")
    from mas.lab.benchmark.dataset import Dataset

    ds = Dataset.from_yaml(
        Path(exp.dataset),
        source_overlay=getattr(exp, "dataset_source", None),
    )
    dataset_items = [item.to_dict() for item in ds]
    if not dataset_items:
        raise ValueError(f"experiment dataset has no items: {exp.dataset}")
    logger.info("Dataset: %s (%d items)", recorded_path(exp.dataset), len(dataset_items))
    return dataset_items


def resolve_flavour_name(cli: Optional[str], experiment_default: Optional[str], start: Path) -> str:
    """``--flavour`` > the experiment ``default_flavour`` > ``mas_lab.benchmark_flavour`` > ``local``."""
    if cli:
        return cli
    if experiment_default:
        logger.info(f"Using default flavour from experiment: {experiment_default}")
        return experiment_default
    from mas.ctl.workspace.config import WorkspaceConfig

    return WorkspaceConfig.load(start).benchmark_flavour or "local"


def print_dry_run(loaded: LoadedExperiment, *, scheduler: str | None = None) -> bool:
    """Print the dry-run summary to stdout. ``False`` when the run would refuse the plan or its manifest."""
    problems: list[str] = []
    exp = loaded.exp
    from mas.lab.benchmark.execution.plan import build_execution_plan, plan_kwargs, skipped_by_scenario

    plan_kw = plan_kwargs(exp, plugin_override=scheduler)
    schedule = plan_kw["schedule"]
    try:
        total: int | str = len(
            build_execution_plan(
                loaded.scenario_ids,
                loaded.dataset_items,
                loaded.n_runs,
                **plan_kw,
            )
        )
        skipped: int | str = skipped_by_scenario(
            loaded.scenario_ids,
            loaded.dataset_items,
            design=plan_kw["design"],
            declared_scenario_ids=list(loaded.declared_scenario_ids) or None,
        )
    except (ValueError, RuntimeError) as exc:  # a dry run reports a plan the run would refuse instead of failing on it
        total = skipped = f"refused ({exc})"
        problems.append(f"plan refused: {exc}")
    print()
    print("=" * 70)
    print("DRY RUN — MAS Benchmark Configuration")
    print("=" * 70)
    print(f"Experiment : {exp.name}")
    if exp.mas and exp.mas.manifest:
        from mas.lab.manifests.ref_checks import manifest_to_run

        try:
            print(f"Manifest   : {manifest_to_run(exp.mas.manifest)}")
        except ValueError as exc:  # report a manifest the run would refuse; do not fail the dry run on it
            print(f"Manifest   : refused ({exc})")
            problems.append(f"manifest refused: {exc}")
    print(f"configs_dir: {loaded.configs_dir}")
    print(f"Scenarios  : {loaded.scenario_ids}")
    print(f"Dataset    : {len(loaded.dataset_items)} items")
    print(f"Runs/item  : {loaded.n_runs}")
    print(f"Scheduler  : {(schedule or {}).get('plugin') or 'default'}")
    print(f"Executor   : {exp.executor.plugin}")
    print(f"Skipped    : {skipped} items skipped by scenario")
    print(f"Total      : {total} executions")
    if isinstance(total, int):
        print(
            f"Estimate   : at least {total} model calls (one per execution; every tool round, delegated agent and "
            "judge metric adds more). Cost depends on the model; try one item and one scenario first."
        )
    _pipeline_specs = loaded.pipeline_specs
    if _pipeline_specs:
        _by_scope: dict = {}
        for s in _pipeline_specs:
            _by_scope.setdefault(s.scope, []).append(s)
        _parts = []
        for scope in ("run", "item", "scenario", "experiment"):
            count = len(_by_scope.get(scope, []))
            if count:
                _parts.append(f"{count} {scope}")
        extra = f" ({', '.join(_parts)})" if _parts else ""
        print(f"Pipeline   : {len(_pipeline_specs)} steps{extra}")
    print("=" * 70)
    if problems:
        print("\n✗ Configuration refused — a live run would stop here:")
        for problem in problems:
            print(f"  - {problem}")
        return False
    print("\n✓ Configuration valid — ready to run")
    return True
