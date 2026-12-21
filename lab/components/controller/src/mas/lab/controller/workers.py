#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Worker implementations."""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from mas.lab.controller.io_capture import capture_worker_io
from mas.lab.controller.jobs import job_error_text, run_worker_job, yaml_error_in_chain
from mas.lab.controller.registry import WorkerRegistry
from mas.lab.controller.worker_model import WorkerKind, WorkerRecord, WorkerStatus
from mas.runtime.aio import new_thread

logger = logging.getLogger(__name__)

# Isolated children by worker id, so ``cancel`` can end them.
_CHILDREN: dict[str, subprocess.Popen[bytes]] = {}
_CHILDREN_LOCK = threading.Lock()

#: The command that starts an isolated worker child (a test points it at a stub).
ISOLATED_ENTRY: list[str] = [sys.executable, "-m", "mas.lab.controller.isolated_run"]

#: Seconds between SIGTERM and SIGKILL when a worker is cancelled.
CANCEL_GRACE_S = 5.0


class WorkerRunner:
    """Runs worker callables in background threads.

    A benchmark, experiment or pipeline worker runs its job in that thread (``isolation: thread``, the default;
    :func:`_run_job` holds the job's settings and output) or, with ``isolation: process``, in a child process
    (:func:`_run_isolated`; the thread only pumps the child's output into the worker record).
    """

    def __init__(self, registry: WorkerRegistry) -> None:
        self.registry = registry
        self._cancel_flags: dict[str, threading.Event] = {}

    def submit(self, record: WorkerRecord, fn: Callable[[], Any]) -> None:
        cancel = threading.Event()
        self._cancel_flags[record.id] = cancel

        def _run() -> None:
            record.status = WorkerStatus.RUNNING
            record.started_at = time.time()
            record.pid = threading.get_ident()
            try:
                if cancel.is_set():
                    record.status = WorkerStatus.CANCELLED
                    return
                result = fn()
                if cancel.is_set():
                    record.status = WorkerStatus.CANCELLED
                elif result is False:
                    record.status = WorkerStatus.FAILED
                    record.exit_code = 1
                    record.error = "worker returned failure"
                else:
                    record.status = WorkerStatus.COMPLETED
                    record.exit_code = 0
                    record.result = result
            except Exception as exc:
                text = job_error_text(exc)
                if cancel.is_set():
                    record.status = WorkerStatus.CANCELLED
                elif yaml_error_in_chain(exc) is None:
                    logger.exception("Worker %s failed", record.id)
                else:
                    logger.error("Worker %s failed: %s", record.id, text)
                if record.status != WorkerStatus.CANCELLED:
                    record.status = WorkerStatus.FAILED
                    record.exit_code = 1
                    record.error = text
                    record.append_stderr(text)
            finally:
                record.finished_at = time.time()
                self._cancel_flags.pop(record.id, None)

        new_thread(target=_run, daemon=True, name=f"worker-{record.id}").start()

    def cancel(self, worker_id: str) -> bool:
        event = self._cancel_flags.get(worker_id)
        if event is not None:
            event.set()
        with _CHILDREN_LOCK:
            child = _CHILDREN.get(worker_id)
        if child is not None:
            _kill_child(child)
        return self.registry.cancel(worker_id)


def _kill_child(proc: subprocess.Popen[bytes]) -> None:
    """SIGTERM the child's whole process group, SIGKILL it after :data:`CANCEL_GRACE_S`."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return

    def _escalate() -> None:
        try:
            proc.wait(timeout=CANCEL_GRACE_S)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    new_thread(target=_escalate, daemon=True, name=f"kill-{proc.pid}").start()


def _pump(stream: Any, append: Callable[[str], None]) -> None:
    import codecs

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while chunk := (stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)):
        if text := decoder.decode(chunk):
            append(text)
    if tail := decoder.decode(b"", final=True):
        append(tail)


def _run_isolated(kind: str, spec: dict, record: WorkerRecord, *, cwd: str | None = None) -> Any:
    """Run one job in a child process with its own stdout, logging, module state and working directory.

    The child's environment is the daemon's allowlist; the job's settings are in ``spec["settings"]``. The secret
    store is the daemon's. The spec goes over stdin, so a secret never shows in argv. The child is its own
    process group, so ``cancel`` ends the whole tree, and its output streams into this worker's record only.
    """
    from mas.lab.secret_host import process_settings
    from mas.runtime.secrets.process import child_env

    store = process_settings()
    payload = json.dumps(
        {
            "spec": spec,
            "host_env": child_env(lab=True),
            "secrets": spec.get("secrets") or (store.to_payload() if store is not None else None),
        }
    ).encode("utf-8")
    result_fd, result_path = tempfile.mkstemp(prefix="mas-worker-", suffix=".json")
    os.close(result_fd)
    try:
        proc = subprocess.Popen(
            [*ISOLATED_ENTRY, kind, "--result", result_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env({"PYTHONUNBUFFERED": "1"}, lab=True),
            cwd=cwd or None,
            start_new_session=True,
        )
        with _CHILDREN_LOCK:
            _CHILDREN[record.id] = proc
        record.pid = proc.pid
        try:
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
            err_thread = new_thread(
                target=_pump,
                args=(proc.stderr, record.append_stderr_chunk),
                daemon=True,
                name=f"worker-{record.id}-err",
            )
            err_thread.start()
            try:
                proc.stdin.write(payload)
                proc.stdin.close()
            except BrokenPipeError:
                pass
            _pump(proc.stdout, record.append_stdout_chunk)
            code = proc.wait()
            err_thread.join(timeout=5)
        finally:
            with _CHILDREN_LOCK:
                _CHILDREN.pop(record.id, None)
        if code != 0:
            raise RuntimeError(f"{kind} run failed (exit {code}) — see the logged error above for the cause")
        try:
            text = Path(result_path).read_text(encoding="utf-8")
            return json.loads(text) if text.strip() else True
        except (OSError, ValueError):
            return True
    finally:
        Path(result_path).unlink(missing_ok=True)


def _workspace_isolation(spec: dict) -> str:
    """Where a job runs when its submitter named none (the UI, the API): the workspace RuntimeEngine, else a thread."""
    from mas.ctl.infra.resolve import resolve_runtime_engine
    from mas.ctl.workspace.config import WorkspaceConfig

    start = Path(spec["cwd"]) if spec.get("cwd") else None
    return (
        resolve_runtime_engine(None, anchor=start, workspace=WorkspaceConfig.load(start)).get("isolation") or "thread"
    )


def _run_job(kind: str, spec: dict, record: WorkerRecord) -> Any:
    """Run one job in the worker's thread (default) or, for ``isolation: process``, in a child process.

    A job that names a working directory (the UI's experiment) needs its own process: the working directory is
    process-wide, and two jobs in one process would change it under each other.
    """
    isolation = spec.get("isolation") or _workspace_isolation(spec)
    if isolation not in ("thread", "process"):
        raise ValueError(f"isolation must be 'thread' or 'process', not {isolation!r}")
    if isolation == "process" or spec.get("cwd"):
        return _run_isolated(kind, spec, record, cwd=str(spec["cwd"]) if spec.get("cwd") else None)
    with capture_worker_io(record):
        return run_worker_job(kind, spec)


def run_benchmark_worker(registry: WorkerRegistry, runner: "WorkerRunner", spec: dict) -> WorkerRecord:
    from mas.lab.secret_host import refuse_other_store

    refuse_other_store(spec.get("secrets"))
    experiment_yaml = Path(spec["experiment_yaml"])
    cmd_parts = ["mas-lab", "benchmark", "run", str(experiment_yaml)]
    for flag in ("force", "dry_run", "single_run", "force_lock"):
        if spec.get(flag):
            cmd_parts.append(f"--{flag.replace('_', '-')}")
    # The CLI's environment (for the fixtures) and the job's settings travel in the spec; the record is shown to
    # clients and must carry neither.
    record = registry.create(
        WorkerKind.BENCHMARK,
        spec={key: value for key, value in spec.items() if key not in ("fixture_env", "settings")},
        command=" ".join(cmd_parts),
        endpoint="/api/benchmark/run",
    )

    def _execute() -> Any:
        return _run_job("benchmark", spec, record)

    runner.submit(record, _execute)
    return record


def run_experiment_worker(registry: WorkerRegistry, runner: "WorkerRunner", spec: dict) -> WorkerRecord:
    """Experiment worker: same engine as a benchmark, live ingest, no stdout dump."""
    experiment_yaml = Path(spec["experiment_yaml"])
    record = registry.create(
        WorkerKind.EXPERIMENT,
        spec=spec,
        command=spec.get("command") or f"mas-lab experiment run {experiment_yaml}",
        endpoint=spec.get("endpoint", "/api/experiment/run"),
    )

    def _execute() -> Any:
        return _run_job("experiment", spec, record)

    runner.submit(record, _execute)
    return record


def run_application_worker(registry: WorkerRegistry, runner: "WorkerRunner", spec: dict) -> WorkerRecord:
    record = registry.create(
        WorkerKind.APPLICATION,
        spec=spec,
        command=spec.get("command", "application run"),
        endpoint=spec.get("endpoint", "/api/run"),
    )

    def _execute() -> dict:
        from mas.lab.runners.constants import DEFAULT_LAB_RUNNER_ID, normalize_runner_id
        from mas.lab.runners.factory import RunnerFactory

        runner_id = normalize_runner_id(spec.get("runner_id", DEFAULT_LAB_RUNNER_ID))
        app_runner = RunnerFactory.get(runner_id)
        output_dir = Path(spec.get("output_dir") or tempfile.mkdtemp(prefix="mas-lab-run-"))
        output_dir.mkdir(parents=True, exist_ok=True)
        result = app_runner.run(
            spec["prompt"],
            config=spec.get("config") or {},
            spec_path=Path(spec["spec_path"]),
            flavour=spec.get("flavour"),
            output_dir=output_dir,
            turns=spec.get("turns"),
            session_id=spec.get("session_id"),
            memory_seeds=spec.get("memory_seeds"),
            run_seed=spec.get("run_seed", 0),
            emulation_plugins=spec.get("emulation_plugins"),
        )
        return {
            "content": result.content,
            "status": result.status,
            "error": result.error,
            "output_dir": str(output_dir),
            "metadata": result.metadata,
        }

    runner.submit(record, _execute)
    return record


def run_pipeline_worker(registry: WorkerRegistry, runner: "WorkerRunner", spec: dict) -> WorkerRecord:
    record = registry.create(
        WorkerKind.PIPELINE,
        spec=spec,
        command=spec.get("command", "pipeline run"),
        endpoint="/api/pipeline/run",
    )

    def _execute() -> Any:
        return _run_job("pipeline", spec, record)

    runner.submit(record, _execute)
    return record
