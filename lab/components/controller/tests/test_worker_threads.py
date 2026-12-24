#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``isolation: thread`` (the default): jobs share the daemon process and keep their own settings and output."""

from __future__ import annotations

import threading
import time

import mas.lab.benchmark.engine as engine_mod
import pytest
from mas.lab.controller.registry import WorkerRegistry
from mas.lab.controller.worker_model import WorkerStatus
from mas.lab.controller.workers import WorkerRunner, run_benchmark_worker
from mas.runtime import settings

_TERMINAL = (WorkerStatus.COMPLETED, WorkerStatus.FAILED, WorkerStatus.CANCELLED)


def _wait(record, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline and record.status not in _TERMINAL:
        time.sleep(0.02)
    assert record.status in _TERMINAL, record.status


def test_two_jobs_with_different_settings_run_together_and_see_only_their_own(monkeypatch) -> None:
    both_running = threading.Barrier(2, timeout=10)
    seen: dict[str, str] = {}

    async def fake_run_benchmark(*, experiment_yaml, options):
        both_running.wait()  # neither job ends before the other has started
        seen[experiment_yaml.name] = settings.get("MAS_CTL_MODEL")
        print(f"model={settings.get('MAS_CTL_MODEL')}")
        return True

    monkeypatch.setattr(engine_mod, "run_benchmark", fake_run_benchmark)
    reg = WorkerRegistry()
    runner = WorkerRunner(reg)
    gpt = run_benchmark_worker(
        reg, runner, {"experiment_yaml": "a.yaml", "settings": {"MAS_CTL_MODEL": "gpt-4o"}, "fixture_env": {}}
    )
    gemma = run_benchmark_worker(reg, runner, {"experiment_yaml": "b.yaml", "settings": {"MAS_CTL_MODEL": "gemma"}})
    _wait(gpt)
    _wait(gemma)
    assert gpt.status == gemma.status == WorkerStatus.COMPLETED
    assert seen == {"a.yaml": "gpt-4o", "b.yaml": "gemma"}
    assert "model=gpt-4o" in gpt.combined_stdout() and "gemma" not in gpt.combined_stdout()
    assert "model=gemma" in gemma.combined_stdout() and "gpt-4o" not in gemma.combined_stdout()
    assert "settings" not in gpt.spec and "fixture_env" not in gpt.spec
    assert settings.get("MAS_CTL_MODEL") == ""  # nothing leaked into the daemon's default


def test_a_spec_without_settings_keeps_the_daemons_default(monkeypatch) -> None:
    async def fake_run_benchmark(*, experiment_yaml, options):
        return settings.get("MAS_CTL_MODEL") == "daemon-model"

    monkeypatch.setattr(engine_mod, "run_benchmark", fake_run_benchmark)
    settings.install_default({"MAS_CTL_MODEL": "daemon-model"})
    try:
        reg = WorkerRegistry()
        record = run_benchmark_worker(reg, WorkerRunner(reg), {"experiment_yaml": "a.yaml"})
        _wait(record)
    finally:
        settings.install_default(None)
    assert record.status == WorkerStatus.COMPLETED


def test_a_failed_run_reports_its_cause_in_the_record(monkeypatch) -> None:
    async def fake_run_benchmark(*, experiment_yaml, options):
        raise RuntimeError("model unreachable")

    monkeypatch.setattr(engine_mod, "run_benchmark", fake_run_benchmark)
    reg = WorkerRegistry()
    record = run_benchmark_worker(reg, WorkerRunner(reg), {"experiment_yaml": "a.yaml"})
    _wait(record)
    assert record.status == WorkerStatus.FAILED
    assert "model unreachable" in record.combined_stderr()


def test_an_unknown_isolation_is_refused() -> None:
    reg = WorkerRegistry()
    record = run_benchmark_worker(reg, WorkerRunner(reg), {"experiment_yaml": "a.yaml", "isolation": "fork"})
    _wait(record)
    assert record.status == WorkerStatus.FAILED
    assert "isolation must be" in (record.error or "")


def test_a_job_with_no_isolation_takes_the_workspace_runtime_engine(tmp_path, monkeypatch) -> None:
    """The UI and the API name no isolation: the ``runtime:`` block of ``config.yaml`` decides, else a thread."""
    from mas.lab.controller.workers import _workspace_isolation

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("MAS_WORKSPACE_ROOT", str(work))
    assert _workspace_isolation({}) == "thread"
    (work / "config.yaml").write_text("runtime:\n  isolation: process\n", encoding="utf-8")
    assert _workspace_isolation({}) == "process"


@pytest.fixture(autouse=True)
def _no_default():
    settings.install_default(None)
