#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab benchmark run`` command."""

from __future__ import annotations

from pathlib import Path

import click
from mas.ctl.cli.bind_flags import control_option
from mas.runtime import settings
from mas.runtime.secrets.process import child_env

CONFIRM_ABOVE = 500


def _asks_before_running() -> bool:
    """Only a person at a terminal is asked; a script, a CI job or a pipe never blocks on a prompt."""
    import sys

    return sys.stdin.isatty() and sys.stdout.isatty()


def _size_warning(shape) -> str:
    """The question put before a large run, in the numbers of this experiment."""
    n = shape.executions
    runs = f"{shape.runs_per_item} run{'s' if shape.runs_per_item != 1 else ''}"
    grid = f" ({shape.scenarios} scenarios x {shape.items} items x {runs})" if shape.is_grid else ""
    steps = shape.pipeline_steps
    if not steps:
        pipeline = ""
    elif shape.model_steps:
        pipeline = f" Pipeline steps that also call a model: {', '.join(shape.model_steps)} ({steps} steps in all)."
    else:
        pipeline = f" None of the {steps} pipeline steps calls a model."
    if shape.undeclared_steps:
        pipeline += f" These do not say whether they call a model: {', '.join(shape.undeclared_steps)}."
    return (
        f"This plans {n} executions{grid}. Each one is a full run of the MAS, so expect at least {n} model calls, "
        f"more for every tool round and every delegated agent.{pipeline} Continue?"
    )


def _confirm_large_run(spec: dict) -> None:
    """Ask once before a run that plans more than ``CONFIRM_ABOVE`` executions, counted from the run's own spec."""
    from mas.lab.benchmark.engine import BenchmarkRunOptions, _is_mas_experiment_yaml
    from mas.lab.benchmark.execution.planner import plan_shape

    options = BenchmarkRunOptions.from_spec(spec)
    path = Path(spec["experiment_yaml"])
    if options.resume or options.run or not _is_mas_experiment_yaml(path):
        return  # a resumed run has its plan already; another schema is refused by the run itself
    try:
        shape = plan_shape(path, options)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if shape.executions > CONFIRM_ABOVE:
        click.confirm(_size_warning(shape), abort=True)


@click.command("run")
@click.argument("experiment_yaml", type=Path, metavar="EXPERIMENT_YAML")
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Force a new run even if a previous run exists (Makefile --force semantics).",
)
@click.option(
    "--override",
    "overrides",
    multiple=True,
    metavar="PATH=VALUE",
    help=(
        "Schema-validated experiment override (repeatable). Applied to experiment.yaml "
        "before -x overlays and --pipeline attachments, so an overlay can supersede it."
    ),
)
@click.option(
    "--resume",
    is_flag=True,
    default=False,
    hidden=True,
    help="(Deprecated) Resume an interrupted run — default behaviour now.",
)
@click.option(
    "--run",
    "run",
    default=None,
    metavar="RUN",
    help="Resume this run: its folder name under the labs root, or its path.",
)
@click.option("--progress/--no-progress", default=True, show_default=True, help="Show real-time progress bar.")
@click.option(
    "--dry-run", is_flag=True, default=False, help="Validate config and show what would be executed without running."
)
@click.option("--max-runs", type=int, default=None, help="Override n_runs from YAML.")
@click.option("--limit-scenarios", type=int, default=None, help="Limit to first N scenarios.")
@click.option("--scenario-id", default=None, help="Run only the scenario with this ID.")
@click.option("--dataset-item", default=None, help="Run only the dataset item with this ID.")
@click.option(
    "--run-plan",
    "plan_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Run only the runs a run-plan file names (see `mas-lab benchmark runs plan`); a CI shard.",
)
@click.option("--sample-scenarios", type=int, default=None, help="Randomly sample N scenarios.")
@click.option("--single-run", is_flag=True, default=False, help="Run exactly 1 scenario for quick pipeline testing.")
@click.option("-o", "--output-dir", type=Path, default=None, help="Output directory for benchmark results.")
@click.option(
    "--trace-cache",
    "trace_cache_dir",
    type=Path,
    default=None,
    help="Override trace-cache directory (CLI > YAML > MAS_TRACE_CACHE > $XDG_CACHE_HOME/mas/traces).",
)
@click.option(
    "--data-cache",
    "data_cache_dir",
    type=Path,
    default=None,
    help="Override step-cache directory (CLI > MAS_DATA_CACHE > <output_dir>/.cache). "
    "Use a shared path to reuse computed pipeline outputs after benchmark import.",
)
@click.option(
    "-y",
    "--yes",
    "assume_yes",
    is_flag=True,
    default=False,
    help=f"Do not ask before a live run of more than {CONFIRM_ABOVE} executions (only a terminal is asked).",
)
@click.option("--force-lock", is_flag=True, default=False, help="Force break existing lock.")
@click.option(
    "--flavour",
    default=None,
    show_default=False,
    help=(
        "Runtime flavour name resolved to <experiment_dir>/flavours/<name>.yaml. "
        "Defaults to experiment's default_flavour, then 'local'."
    ),
)
@control_option
@click.option(
    "--infra",
    "infra",
    default=None,
    show_default=False,
    help=(
        "Infra bundle name resolved to <experiment_dir>/infra/<name>.yaml. "
        "Selects which infrastructure services (OTel collector, storage, …) "
        "are provisioned by service_start / service_stop pipeline steps. "
        "Defaults to experiment's default_infra (opt-in, no default)."
    ),
)
@click.option(
    "--scheduler",
    default=None,
    help="Registered scheduler id; overrides YAML schedule.plugin.",
)
@click.option(
    "--set",
    "step_overrides",
    multiple=True,
    metavar="STEP.KEY=VALUE",
    help=(
        "Override a pipeline step config key from the CLI. "
        "Format: STEP_TYPE.key=value (e.g. --set export_otel.destination=mock). "
        "Value is auto-coerced: 'true'/'false' → bool, integers → int. "
        "Can be repeated for multiple overrides."
    ),
)
@click.option(
    "--pipeline",
    "pipeline_attachments",
    multiple=True,
    metavar="LEVEL[:PHASE]:REF",
    help=(
        "Attach a pipeline YAML after experiment hooks (same order as repeated flags). "
        "Format: run:post:kg:pipelines/native-to-kg.yaml "
        "or run:kg:pipelines/native-to-kg.yaml (phase defaults to post). "
        "Levels: run, item, scenario, experiment "
        "(deprecated aliases: test = item, application = experiment)."
    ),
)
@click.option(
    "-x",
    "--experiment-overlay",
    "experiment_overlays",
    multiple=True,
    metavar="OVERLAY_YAML",
    help=(
        "Apply an experiment overlay before running. "
        "Overlays deep-merge into experiment.yaml (RFC 7386 merge patch): mappings "
        "merge, but lists (run.post, experiment.post, …) are REPLACED, so an overlay "
        "that sets a hook list must carry the full desired list. "
        "Multiple -x flags are applied in order. "
        "Paths are resolved relative to experiment.yaml's directory."
    ),
)
@click.option(
    "-b",
    "--background",
    "background",
    is_flag=True,
    default=False,
    help="Submit via controller daemon and return immediately (print worker id).",
)
@click.option(
    "--allow-non-reproducible",
    "allow_non_reproducible",
    is_flag=True,
    default=False,
    help="Run a lab that leaves something that changes its result to the machine (no model named, or generation "
    "limits or pipeline steps the lab does not declare). A warning says what.",
)
@click.option(
    "--clean-stale",
    "clean_stale",
    is_flag=True,
    default=False,
    help="Remove benchmark output for scenarios no longer in the experiment YAML "
    "(and unreferenced trace-cache entries when enabled in config).",
)
@click.option(
    "--isolation",
    type=click.Choice(["thread", "process"]),
    default=None,
    help="Where the controller runs this job: in a thread of the daemon, or in a child process of its own "
    "(its own module state and working directory; a cancel kills the whole process group). Overrides the "
    "`isolation` of the RuntimeEngine (workspace runtime_refs); default thread.",
)
def run_cmd(
    experiment_yaml: Path,
    force: bool,
    resume: bool,
    run: str | None,
    overrides: tuple[str, ...],
    progress: bool,
    dry_run: bool,
    max_runs: int | None,
    limit_scenarios: int | None,
    sample_scenarios: int | None,
    scenario_id: str | None,
    dataset_item: str | None,
    plan_file: Path | None,
    single_run: bool,
    output_dir: Path | None,
    trace_cache_dir: Path | None,
    data_cache_dir: Path | None,
    force_lock: bool,
    flavour: str | None,
    controls: tuple[str, ...],
    infra: str | None,
    scheduler: str | None,
    step_overrides: tuple[str, ...],
    pipeline_attachments: tuple[str, ...],
    experiment_overlays: tuple[str, ...],
    background: bool,
    allow_non_reproducible: bool,
    clean_stale: bool,
    isolation: str | None,
    assume_yes: bool,
) -> None:
    """Run a benchmark from an experiment YAML via the controller daemon.

    MAS ``--dry-run`` (without ``-b``) validates in-process — no daemon required.
    Legacy experiment dry-runs and all non-dry runs use the daemon. Without ``-b``,
    the CLI polls the worker and streams stdout/stderr until completion.

    Use ``-b``/``--background`` to submit and exit immediately with the worker id.
    """
    from mas.lab.cli.commands.benchmark.reproducible import non_reproducible_reasons

    reasons = non_reproducible_reasons(experiment_yaml, infra_name=infra)
    if reasons:
        lines = "\n".join(f"  - {r}" for r in reasons)
        if not allow_non_reproducible:
            raise click.ClickException(
                f"this lab is not reproducible:\n{lines}\n"
                "The lab fixes what changes a result: its model (`models: {main: <model>}`) and any generation "
                "limit or pipeline step (an `infra_refs` file inside the lab). The infra of the machine only routes. "
                "Or run it anyway with --allow-non-reproducible."
            )
        click.echo(f"warning: NOT REPRODUCIBLE: this run depends on the machine:\n{lines}", err=True)
    plugin_override = scheduler
    if dry_run and not background:
        from mas.lab.benchmark.engine import _is_mas_experiment_yaml
        from mas.lab.benchmark.worker import run_benchmark_sync

        if _is_mas_experiment_yaml(experiment_yaml.resolve()):
            ok = run_benchmark_sync(
                experiment_yaml,
                dry_run=True,
                overrides=list(overrides),
                force=force,
                max_runs=max_runs,
                limit_scenarios=limit_scenarios,
                scenario_id=scenario_id,
                dataset_item=dataset_item,
                plan_file=plan_file,
                sample_scenarios=sample_scenarios,
                single_run=single_run,
                output_dir=output_dir,
                trace_cache_dir=trace_cache_dir,
                data_cache_dir=data_cache_dir,
                force_lock=force_lock,
                flavour_name=flavour,
                controls=list(controls),
                infra_name=infra,
                scheduler=plugin_override,
                step_overrides=list(step_overrides),
                pipeline_attachments=list(pipeline_attachments),
                experiment_overlays=list(experiment_overlays),
                clean_stale=clean_stale or None,
            )
            raise SystemExit(0 if ok else 1)

    from mas.lab.cli.isolation import resolve_isolation
    from mas.lab.controller.client import ControllerClient, follow_worker

    spec = {
        "experiment_yaml": str(experiment_yaml.resolve()),
        "overrides": list(overrides),
        "progress": progress,
        "resume": resume,
        "force": force,
        "run": run,
        "dry_run": dry_run,
        "max_runs": max_runs,
        "limit_scenarios": limit_scenarios,
        "scenario_id": scenario_id,
        "dataset_item": dataset_item,
        "plan_file": str(plan_file.resolve()) if plan_file else None,
        "sample_scenarios": sample_scenarios,
        "single_run": single_run,
        "output_dir": str(output_dir) if output_dir else None,
        "trace_cache_dir": str(trace_cache_dir) if trace_cache_dir else None,
        "data_cache_dir": str(data_cache_dir) if data_cache_dir else None,
        "force_lock": force_lock,
        "flavour_name": flavour,
        "controls": list(controls),
        "infra_name": infra,
        "plugin_override": plugin_override,
        "step_overrides": list(step_overrides),
        "pipeline_attachments": list(pipeline_attachments),
        "experiment_overlays": list(experiment_overlays),
        "clean_stale": clean_stale,
        # Allowlist only. Fixture processes do not inherit the host snapshot.
        "fixture_env": child_env(lab=True),
        # The one place the environment is read: the run settings of this command line travel with the job.
        "settings": settings.snapshot(),
        "isolation": resolve_isolation(isolation, overrides=overrides),
    }
    from mas.lab.secret_host import process_settings

    spec["secrets"] = (store := process_settings()) and store.to_payload()  # the daemon refuses another store

    if not dry_run and not background and not assume_yes and _asks_before_running():
        _confirm_large_run(spec)

    client = ControllerClient()
    client.ensure_running(restart_stale=True)
    result = client.call("submit_benchmark", spec)
    worker_id = result["worker_id"]

    if background:
        click.echo(worker_id)
        raise SystemExit(0)

    detail = follow_worker(worker_id, poll=0.5, stream=True)
    ok = detail.get("status") == "completed" and (detail.get("exit_code") in (0, None))
    raise SystemExit(0 if ok else 1)
