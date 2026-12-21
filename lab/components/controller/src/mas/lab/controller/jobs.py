#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Background job tracking and execution."""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import yaml
from mas.runtime.spec.yaml_errors import YamlLoadError, yaml_error_text

logger = logging.getLogger(__name__)


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    INTERRUPTED = "interrupted"


TERMINAL_STATUSES = {
    JobStatus.COMPLETED,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
    JobStatus.TIMEOUT,
    JobStatus.INTERRUPTED,
}


def _job_origin(request_body: dict | None) -> str | None:
    body = request_body or {}
    ref = body.get("demo_ui_ref")
    if isinstance(ref, dict):
        origin = ref.get("origin")
        return str(origin) if origin else None
    return None


@dataclass
class Job:
    id: str
    endpoint: str
    command: str
    status: JobStatus
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    pid: Optional[int] = None
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    error: Optional[str] = None
    response: str = ""
    error_message: str = ""
    error_detail: str = ""
    session_id: str = ""
    request_body: dict = field(default_factory=dict)
    log_path: Optional[str] = None
    _proc: Optional[asyncio.subprocess.Process] = field(default=None, repr=False)
    _task: Optional[asyncio.Task] = field(default=None, repr=False)

    def to_dict(self) -> dict:
        stdout = self.stdout
        if not stdout and self.log_path:
            try:
                stdout = Path(self.log_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                stdout = ""
        return {
            "id": self.id,
            "endpoint": self.endpoint,
            "command": self.command,
            "status": self.status.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "pid": self.pid,
            "exit_code": self.exit_code,
            "stdout": stdout,
            "stderr": self.stderr,
            "error": self.error,
            "response": self.response,
            "error_message": self.error_message,
            "error_detail": self.error_detail,
            "session_id": self.session_id,
            "request_body": self.request_body,
            "log_path": self.log_path,
        }

    def to_summary(self) -> dict:
        return {
            "id": self.id,
            "endpoint": self.endpoint,
            "command": self.command,
            "status": self.status.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "pid": self.pid,
            "exit_code": self.exit_code,
            "origin": _job_origin(self.request_body),
        }


_jobs: dict[str, Job] = {}


def yaml_error_in_chain(exc: BaseException) -> BaseException | None:
    """The YAML error *exc* is, or was raised from or while handling, if any."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, yaml.YAMLError):
            return current
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def job_error_text(exc: BaseException) -> str:
    """The stored or logged error of a failed job.

    ``str()`` of a YAML error, and of any error raised from one, quotes the document: such an
    error is shown as its type name and the YAML position only.
    """
    found = yaml_error_in_chain(exc)
    if found is None:
        return str(exc)
    text = str(found) if isinstance(found, YamlLoadError) else yaml_error_text(found)
    return f"{type(exc).__name__}: {text}"


def print_failure() -> None:
    """Print the exception being handled to stderr, which the worker record captures.

    A failure that comes from a YAML error prints its type and position only: the traceback
    would carry the error's text, which quotes the document.
    """
    exc = sys.exc_info()[1]
    if exc is not None and yaml_error_in_chain(exc) is not None:
        print(job_error_text(exc), file=sys.stderr)
        return
    traceback.print_exc()


def run_spec_with_demo_ui(spec: dict) -> dict:
    """The run spec the benchmark engine gets: the UI's choices as explicit keys.

    ``workspace_infra_refs`` is the list that replaces the workspace's (empty: ignore the
    caller's infra refs and use the workspace list; absent: leave the CLI's override alone, see
    ``keep_process_infra``). ``llm_cache_path`` is the default judge cache of a UI live job.
    """
    live = {**spec, "progress": False}
    refs = [str(item) for item in (spec.get("infra_refs") or []) if item]
    if refs:
        live["workspace_infra_refs"] = refs
    elif not spec.get("keep_process_infra"):
        live["workspace_infra_refs"] = []
    cwd = spec.get("cwd")
    if cwd and not spec.get("llm_cache_path"):
        live["llm_cache_path"] = str(Path(cwd) / "infra" / ".cache" / "eval.llm-cache.json")
    return live


def _run_pipeline(spec: dict) -> Any:
    from mas.lab.benchmark.pipeline import Pipeline, PipelineExecutor
    from mas.lab.benchmark.pipeline.channel import install_channel
    from mas.lab.benchmark.pipeline.cli import _load_lab_custom_steps
    from mas.lab.lab.config import discover_lab_context, inject_lab_libraries

    pipeline_yaml = Path(spec["pipeline_yaml"])
    inject_lab_libraries(discover_lab_context(pipeline_yaml.resolve()))
    _load_lab_custom_steps(pipeline_yaml.resolve())
    try:
        install_channel()
    except Exception:
        pass
    pipeline = Pipeline.from_yaml(pipeline_yaml)
    executor = PipelineExecutor(
        pipeline,
        output_dir=Path(spec["output_dir"]) if spec.get("output_dir") else None,
    )
    result = asyncio.run(
        executor.run(
            steps=spec.get("only"),
            force_rerun=spec.get("force"),
            dry_run=spec.get("dry_run", False),
            parallel=spec.get("parallel", True),
            template_vars=spec.get("variables") or {},
        )
    )
    if not result.success:
        raise RuntimeError(f"pipeline failed — {result.summary()}")
    return {"success": True, "summary": result.summary()}


def run_worker_job(kind: str, spec: dict) -> Any:
    """Run one benchmark, experiment or pipeline job to its end, inside the job's own settings.

    The one body of both isolation modes: a controller thread (the default) and the isolated child process.
    A failure prints its cause to stderr (the worker record's) and is raised; a run that ends false raises too.
    """
    from mas.ctl.service.env import job_exports
    from mas.runtime import settings

    with settings.using(spec.get("settings")), job_exports():
        try:
            if kind == "pipeline":
                return _run_pipeline(spec)
            from mas.lab.benchmark.engine import BenchmarkRunOptions, run_benchmark

            options_spec = run_spec_with_demo_ui(spec) if kind == "experiment" else spec
            ok = asyncio.run(
                run_benchmark(
                    experiment_yaml=Path(spec["experiment_yaml"]),
                    options=BenchmarkRunOptions.from_spec(options_spec),
                )
            )
        except Exception:
            print_failure()
            raise
    if not ok:
        raise RuntimeError(f"{kind} run failed — see the logged error above for the cause")
    return True


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def run_job(
    job: Job,
    cmd: list[str],
    cwd: Path,
    timeout: int | None,
    env: dict,
    cleanup_paths: list[Path] | None = None,
) -> None:
    """Background coroutine that executes the command and updates the job."""
    job.status = JobStatus.RUNNING
    job.started_at = now_iso()

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        job.pid = proc.pid
        job._proc = proc

        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)

        job.exit_code = proc.returncode
        job.stdout = stdout.decode(errors="replace")
        job.stderr = stderr.decode(errors="replace")
        job.status = JobStatus.COMPLETED if proc.returncode == 0 else JobStatus.FAILED
        if proc.returncode != 0:
            job.error = f"Command failed with exit code {proc.returncode}"

    except asyncio.TimeoutError:
        if job._proc:
            job._proc.kill()
            await job._proc.communicate()
        job.status = JobStatus.TIMEOUT
        job.error = f"Command timed out after {timeout}s"

    except asyncio.CancelledError:
        if job._proc and job._proc.returncode is None:
            job._proc.kill()
            await job._proc.communicate()
        job.status = JobStatus.CANCELLED
        job.error = "Job was cancelled"

    except FileNotFoundError:
        job.status = JobStatus.FAILED
        job.error = f"Command not found: {cmd[0]}. Ensure mas-runtime is on PATH."

    except Exception as exc:
        job.status = JobStatus.FAILED
        job.error = job_error_text(exc)

    finally:
        job.finished_at = now_iso()
        job._proc = None
        _persist(job)
        if cleanup_paths:
            for p in cleanup_paths:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)


async def run_agent_chat_job(
    job: Job,
    manifest_yaml: str,
    query: str,
    lib_dir: Path,
    flavour: Optional[str],
    session_id: str,
    timeout: int | None,
) -> None:
    """Background coroutine: run one agent turn in-process (no subprocess)."""
    from mas.lab.controller.agent_chat import run_agent_turn

    job.status = JobStatus.RUNNING
    job.started_at = now_iso()

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                run_agent_turn,
                manifest_yaml,
                query,
                base_dir=lib_dir,
                flavour=flavour,
                session_id=session_id,
            ),
            timeout=timeout,
        )
        job.response = result.response
        job.error_message = result.error_message
        job.error_detail = result.error_detail
        job.session_id = result.session_id

        if result.status == "ok":
            job.status = JobStatus.COMPLETED
            job.exit_code = 0
        else:
            job.status = JobStatus.FAILED
            job.exit_code = 1
            job.error = result.error_message

    except asyncio.TimeoutError:
        job.status = JobStatus.TIMEOUT
        job.error = f"Agent timed out after {timeout}s"
        job.error_message = job.error

    except asyncio.CancelledError:
        job.status = JobStatus.CANCELLED
        job.error = "Job was cancelled"
        job.error_message = job.error

    except Exception as exc:
        job.status = JobStatus.FAILED
        job.error = job_error_text(exc)
        job.error_message = job.error

    finally:
        job.finished_at = now_iso()
        _persist(job)


def submit_agent_chat_job(
    endpoint: str,
    manifest_yaml: str,
    query: str,
    lib_dir: Path,
    flavour: Optional[str] = None,
    session_id: Optional[str] = None,
    timeout: int | None = None,
    request_body: dict | None = None,
) -> Job:
    """Create a chat job, launch in-process agent turn, return immediately."""
    sid = session_id or str(uuid.uuid4())

    job = Job(
        id=str(uuid.uuid4()),
        endpoint=endpoint,
        command=f"agent-chat({lib_dir.name})",
        status=JobStatus.PENDING,
        created_at=now_iso(),
        session_id=sid,
        request_body=request_body or {},
    )
    _jobs[job.id] = job

    task = asyncio.create_task(
        run_agent_chat_job(
            job,
            manifest_yaml,
            query,
            lib_dir,
            flavour,
            sid,
            timeout,
        )
    )
    job._task = task

    logger.info("Agent chat job %s submitted (session=%s)", job.id, sid)
    _persist(job)
    return job


def submit_job(
    endpoint: str,
    cmd: list[str],
    cwd: Path,
    timeout: int | None = None,
    env_override: dict[str, str] | None = None,
    request_body: dict | None = None,
    cleanup_paths: list[Path] | None = None,
) -> Job:
    """Create a job, launch it in the background, return immediately."""
    from mas.lab.controller.manifest_validation import refuse_secret_fields
    from mas.runtime.secrets.process import child_env

    # The command and the request body are logged and stored: neither may carry a secret.
    refuse_secret_fields({"command": cmd, "request": request_body or {}}, source=endpoint)
    env = child_env(env_override, lab=True)

    job = Job(
        id=str(uuid.uuid4()),
        endpoint=endpoint,
        command=" ".join(cmd),
        status=JobStatus.PENDING,
        created_at=now_iso(),
        request_body=request_body or {},
    )
    _jobs[job.id] = job

    task = asyncio.create_task(run_job(job, cmd, cwd, timeout, env, cleanup_paths))
    job._task = task

    logger.info("Job %s submitted: %s", job.id, job.command)
    _persist(job)
    return job


def get_job(job_id: str) -> Job | None:
    return _jobs.get(job_id)


def _persist(job: Job) -> None:
    try:
        from mas.lab.controller.job_store import get_job_store

        get_job_store().save(job.to_dict())
    except Exception as exc:
        logger.debug("job persist skipped: %s", exc)


def load_jobs_from_store() -> None:
    """Hydrate the in-memory map from the durable store (controller restart)."""
    from mas.lab.controller.job_store import get_job_store

    for record in get_job_store().load_all():
        status_raw = str(record.get("status") or "failed")
        try:
            status = JobStatus(status_raw)
        except ValueError:
            status = JobStatus.FAILED
        job = Job(
            id=str(record.get("id") or ""),
            endpoint=str(record.get("endpoint") or ""),
            command=str(record.get("command") or ""),
            status=status,
            created_at=str(record.get("created_at") or now_iso()),
            started_at=record.get("started_at"),
            finished_at=record.get("finished_at"),
            pid=record.get("pid"),
            exit_code=record.get("exit_code"),
            error=record.get("error"),
            request_body=record.get("request_body") or {},
            log_path=record.get("log_path"),
        )
        if job.id:
            _jobs[job.id] = job


def reconcile_jobs() -> None:
    """After a restart, mark in-flight jobs interrupted unless results exist."""
    for job in list(_jobs.values()):
        if job.status in TERMINAL_STATUSES:
            continue
        workspace = (job.request_body or {}).get("workspace")
        completed = False
        if workspace:
            results = Path(workspace) / "out" / "results"
            if results.is_dir() and any(results.iterdir()):
                completed = True
        if completed:
            job.status = JobStatus.COMPLETED
            job.finished_at = now_iso()
        else:
            job.status = JobStatus.INTERRUPTED
            job.error = "Job interrupted because the server restarted"
            job.finished_at = now_iso()
        _persist(job)
