#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Lab API a pipeline step may call: schedule a batch, read it, stop it, ask for next runs.

Authenticated like any other control call (controller RPC / HTTP). A budget owned
by the pipeline bounds how many batches it may start, so a runaway loop stops.

A batch runs wherever its runner puts it: the controller when one is running in
this process, otherwise a child ``mas-lab benchmark run``. Either way the batch
writes an ordinary results tree, which is all the rest of this module reads.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from mas.lab.benchmark.execution.roles import PlannedRun
from mas.lab.benchmark.execution.wire import read_results, run_run_dir
from mas.runtime.secrets import child_env

MAX_BATCH_DEPTH = 3
"""Most batches that may start one another (a batch's own pipeline scheduling another ...)."""
DEPTH_MARKER = ".mas-batch-depth"
TERMINAL = frozenset({"complete", "error", "stopped"})

_LOCK = threading.Lock()
_BATCHES: dict[str, "BatchHandle"] = {}
_RUNNER: Callable[["BatchHandle"], Any] | None = None


class BatchBudget:
    """How many batches one owner may start; ``None`` (the default) is no limit. Guarded by the module lock."""

    def __init__(self, max_scheduled_batches: int | None = None) -> None:
        self.max_scheduled_batches = None if max_scheduled_batches is None else max(1, int(max_scheduled_batches))
        self.started = 0

    def lower(self, cap: int) -> None:
        with _LOCK:
            cap = max(1, int(cap))
            self.max_scheduled_batches = (
                cap if self.max_scheduled_batches is None else min(self.max_scheduled_batches, cap)
            )

    def claim(self) -> None:
        with _LOCK:
            if self.max_scheduled_batches is not None and self.started >= self.max_scheduled_batches:
                raise ValueError(
                    f"pipeline scheduled {self.started} batches (max {self.max_scheduled_batches}); refusing another"
                )
            self.started += 1


def pipeline_budget(pipeline: Any) -> BatchBudget:
    """The one budget of a pipeline run, kept on the pipeline so every step of it shares it."""
    with _LOCK:
        budget = getattr(pipeline, "_batch_budget", None)
        if budget is None:
            cap = getattr(getattr(pipeline, "config", None), "max_scheduled_batches", None)
            budget = BatchBudget(None if cap is None else int(cap))
            pipeline._batch_budget = budget
        return budget


def set_batch_runner(runner: Callable[["BatchHandle"], Any] | None) -> None:
    """Tests inject a fake. Production uses the controller or a child process."""
    global _RUNNER
    _RUNNER = runner


def reset_batches() -> None:
    """Drop in-memory handles. Tests call this so batches do not leak."""
    with _LOCK:
        for handle in _BATCHES.values():
            handle.kill()
        _BATCHES.clear()
    set_batch_runner(None)


@dataclass
class BatchHandle:
    """One scheduled experiment batch."""

    batch_id: str
    experiment_yaml: Path
    output_dir: Path
    worker_id: str = ""
    status: str = "queued"
    error: str = ""
    runs: list[PlannedRun] = field(default_factory=list)
    dir_names: dict[str, str] = field(default_factory=dict)
    process: Any = None
    stderr_file: Any = None
    plan_file: Path | None = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "experiment_yaml": str(self.experiment_yaml),
            "output_dir": str(self.output_dir),
            "worker_id": self.worker_id,
            "status": self.status,
            "error": self.error,
            "n_runs": len(self.runs),
        }

    def results(self) -> dict[str, Any]:
        snap = self.snapshot()
        snap["incomplete"] = [run.id for run in incomplete_runs(self)]
        return snap

    def run_dir(self, run: PlannedRun) -> Path:
        return run_run_dir(self.output_dir, run, self.dir_names)

    def kill(self) -> None:
        proc = self.process
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def stop(self) -> dict[str, Any]:
        api = _controller() if self.worker_id else None
        if api is not None:
            api.cancel_worker(self.worker_id)
        self.kill()
        if self.status not in TERMINAL:
            self.status = "stopped"
        return self.snapshot()


def _controller():
    """The controller API running in this process, or ``None``."""
    from mas.lab.controller.api import peek_controller_api

    return peek_controller_api()


def _spawn_child(handle: BatchHandle) -> None:
    """Run the batch as a child ``mas-lab benchmark run`` writing into ``handle.output_dir``."""
    code = "import sys; from mas.lab.cli import app; app()"
    handle.stderr_file = tempfile.TemporaryFile()
    handle.process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            code,
            "benchmark",
            "run",
            str(handle.experiment_yaml),
            "-o",
            str(handle.output_dir),
            "--no-progress",
            *(["--run-plan", str(handle.plan_file)] if handle.plan_file else []),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=handle.stderr_file,
        env=child_env(lab=True),
    )
    handle.status = "running"


def _default_runner(handle: BatchHandle) -> None:
    api = _controller()
    if api is None:
        _spawn_child(handle)
        return
    spec = {"experiment_yaml": str(handle.experiment_yaml), "output_dir": str(handle.output_dir)}
    if handle.plan_file:
        spec["plan_file"] = str(handle.plan_file)
    result = api.submit_experiment(spec)
    handle.worker_id = str(result.get("worker_id") or result.get("job_id") or "")
    handle.status = "running"


def batch_depth(directory: Path | str | None) -> int:
    """How many batches deep *directory* sits: the nearest ancestor marker, else 0."""
    if directory is None:
        return 0
    path = Path(directory).expanduser().resolve()
    for candidate in (path, *path.parents):
        marker = candidate / DEPTH_MARKER
        if marker.is_file():
            try:
                return max(0, int(marker.read_text(encoding="utf-8").strip()))
            except (OSError, ValueError):
                return MAX_BATCH_DEPTH  # an unreadable marker is not a reason to allow more
    return 0


def schedule_batch(
    experiment_yaml: Path | str,
    *,
    budget: BatchBudget | None = None,
    output_dir: Path | str | None = None,
    plan_file: Path | str | None = None,
    lineage_dir: Path | str | None = None,
    max_scheduled_batches: int | None = None,
    runner: Callable[[BatchHandle], Any] | None = None,
) -> BatchHandle:
    """Schedule a new experiment batch. ``budget`` is the pipeline's; ``None`` means the caller bounds it.

    ``lineage_dir`` is where the caller's own results live: a batch started from inside a
    batch sits one level deeper, and more than ``MAX_BATCH_DEPTH`` levels is refused (each
    child has its own budget, so the budget alone cannot stop a batch that schedules itself).

    The experiment is loaded and planned first, so a bad file costs no budget. A batch that
    fails to start is returned with ``status == "error"``.
    """
    path = Path(experiment_yaml).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"experiment yaml not found: {path}")
    depth = batch_depth(lineage_dir)
    if depth >= MAX_BATCH_DEPTH:
        raise ValueError(f"batches started from batches are {depth} deep (max {MAX_BATCH_DEPTH}); refusing another")
    from mas.lab.benchmark.execution.planner import plan_experiment

    loaded, runs = plan_experiment(path)
    if plan_file is not None:
        from mas.lab.benchmark.execution.wire import read_plan, select_runs

        runs, _ = select_runs(runs, read_plan(Path(plan_file)))
    if budget is not None:
        if max_scheduled_batches is not None:
            budget.lower(max_scheduled_batches)
        budget.claim()
    batch_id = uuid.uuid4().hex[:12]
    out = Path(output_dir).expanduser().resolve() if output_dir else path.parent / "output-batches" / batch_id
    handle = BatchHandle(
        batch_id=batch_id,
        experiment_yaml=path,
        output_dir=out,
        runs=runs,
        dir_names={s.id: s.output_dir_name for s in loaded.exp.scenarios},
        plan_file=Path(plan_file).resolve() if plan_file else None,
    )
    out.mkdir(parents=True, exist_ok=True)
    (out / DEPTH_MARKER).write_text(str(depth + 1), encoding="utf-8")
    with _LOCK:
        _BATCHES[batch_id] = handle
    try:
        (runner or _RUNNER or _default_runner)(handle)
    except Exception as exc:
        handle.status = "error"
        handle.error = str(exc)
    return handle


def get_batch(batch_id: str) -> BatchHandle | None:
    with _LOCK:
        return _BATCHES.get(batch_id)


def stop_batch(batch_id: str) -> dict[str, Any]:
    handle = get_batch(batch_id)
    if handle is None:
        raise KeyError(f"unknown batch {batch_id!r}")
    return handle.stop()


def batch_status(batch_id: str) -> dict[str, Any]:
    handle = get_batch(batch_id)
    if handle is None:
        raise KeyError(f"unknown batch {batch_id!r}")
    _refresh(handle)
    return handle.results()


def _refresh(handle: BatchHandle) -> None:
    if handle.status in TERMINAL:
        return
    proc = handle.process
    if proc is not None:
        code = proc.poll()
        if code is None:
            return
        if code == 0:
            handle.status = "complete"
        else:
            handle.status = "error"
            tail = ""
            if handle.stderr_file is not None:
                handle.stderr_file.seek(0)
                tail = handle.stderr_file.read()[-800:].decode("utf-8", "replace")
            handle.error = f"batch process exited {code}: {tail}".strip()
        return
    if not handle.worker_id:
        return
    api = _controller()
    if api is None:
        return
    detail = api.get_worker(handle.worker_id)
    if not detail:
        return
    status = str(detail.get("status") or handle.status)
    if status in {"completed", "complete", "ok"}:
        handle.status = "complete"
    elif status in {"failed", "error"}:
        handle.status = "error"
        handle.error = str(detail.get("error") or handle.error)
    elif status in {"cancelled", "canceled"}:
        handle.status = "stopped"
    else:
        handle.status = status


def incomplete_runs(handle: BatchHandle) -> list[PlannedRun]:
    """Runs without a complete result under the batch's output tree."""
    results = read_results(handle.output_dir, handle.runs, handle.dir_names)
    return [run for run in handle.runs if not results[run.id].complete]


def next_runs(
    *,
    handle: BatchHandle | None = None,
    runs: list[PlannedRun] | None = None,
    scores: dict[str, float] | None = None,
    strategy: str | None = None,
    keep_fraction: float | None = None,
    keep_n: int | None = None,
    params: dict[str, Any] | None = None,
) -> list[PlannedRun]:
    """The next runs, chosen by the ``run_selector`` plugin named *strategy* (the default selector when ``None``).

    The pool is *runs*, or the runs of *handle*: a selector with ``pool == "incomplete"``
    (the default) gets the batch's unfinished runs, the others get every planned run,
    since ranking needs every scenario. ``params`` go to the selector; ``keep_fraction``
    and ``keep_n`` are the older spelling of two params and are passed only to a selector
    that takes them. ``scores`` maps scenario ids to scores.
    """
    from mas.lab.benchmark.execution.roles import SelectContext, resolve_run_selector

    selector = resolve_run_selector(strategy)
    merged = dict(params or {})
    for key, value in (("keep_fraction", keep_fraction), ("keep_n", keep_n)):
        if value is not None and key in selector.PARAM_NAMES:
            merged.setdefault(key, value)
    selector.validate_params(merged)
    if runs is not None:
        pool = list(runs)
    elif handle is not None:
        pool = incomplete_runs(handle) if selector.pool == "incomplete" else list(handle.runs)
    else:
        raise ValueError("next_runs needs runs or a batch")
    return selector.select(pool, SelectContext(dict(scores or {}), merged))
