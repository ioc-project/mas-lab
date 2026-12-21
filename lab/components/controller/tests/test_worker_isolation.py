#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``isolation: process``: benchmark / experiment / pipeline workers run in isolated child processes."""

from __future__ import annotations

import os
import stat
import sys
import textwrap
import threading
import time
from pathlib import Path

import mas.lab.controller.workers as workers_mod
import pytest
from mas.lab.controller.registry import WorkerRegistry
from mas.lab.controller.worker_model import WorkerStatus
from mas.lab.controller.workers import WorkerRunner, run_benchmark_worker, run_experiment_worker

_TERMINAL = (WorkerStatus.COMPLETED, WorkerStatus.FAILED, WorkerStatus.CANCELLED)

_STUB = textwrap.dedent(
    """
    import json, logging, os, subprocess, sys, time
    kind = sys.argv[1]
    result = sys.argv[sys.argv.index("--result") + 1]
    payload = json.loads(sys.stdin.read())
    spec = payload["spec"]
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    mode = spec.get("mode", "tokens")
    if mode == "tokens":
        for i in range(20):
            print(f"out-{spec['token']}-{i}", flush=True)
            logging.getLogger("x").error("err-%s-%s", spec["token"], i)
            time.sleep(0.02)
    elif mode == "env":
        print("cwd=" + os.getcwd())
        for name in spec["names"]:
            print(f"{name}={spec.get('settings', {}).get(name, '<unset>')}")
        print("secrets=" + json.dumps(payload["secrets"]))
    elif mode == "hang":
        child = subprocess.Popen(["sleep", "60"])
        open(spec["pid_file"], "w").write(str(child.pid))
        time.sleep(60)
    json.dump({"kind": kind, "token": spec.get("token")}, open(result, "w"))
    """
)


@pytest.fixture
def stub_entry(tmp_path, monkeypatch):
    script = tmp_path / "stub_worker.py"
    script.write_text(_STUB, encoding="utf-8")
    monkeypatch.setattr(workers_mod, "ISOLATED_ENTRY", [sys.executable, str(script)])
    monkeypatch.setattr(workers_mod, "CANCEL_GRACE_S", 0.5)
    return script


def _wait(record, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline and record.status not in _TERMINAL:
        time.sleep(0.05)
    assert record.status in _TERMINAL, record.status


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    out = os.popen(f"ps -o stat= -p {pid}").read().strip()  # a zombie still answers kill(0)
    return bool(out) and not out.startswith("Z")


def test_concurrent_workers_keep_their_own_output(stub_entry) -> None:
    reg = WorkerRegistry()
    runner = WorkerRunner(reg)
    a = run_benchmark_worker(
        reg, runner, {"experiment_yaml": "a.yaml", "isolation": "process", "mode": "tokens", "token": "AAA"}
    )
    b = run_benchmark_worker(
        reg, runner, {"experiment_yaml": "b.yaml", "isolation": "process", "mode": "tokens", "token": "BBB"}
    )
    _wait(a)
    _wait(b)
    assert a.status == b.status == WorkerStatus.COMPLETED
    for record, mine, other in ((a, "AAA", "BBB"), (b, "BBB", "AAA")):
        out, err = record.combined_stdout(), record.combined_stderr()
        assert f"out-{mine}-19" in out and f"err-{mine}-19" in err
        assert other not in out and other not in err
        assert record.result == {"kind": "benchmark", "token": mine}


def test_each_job_gets_the_environment_of_its_own_caller(stub_entry) -> None:
    """Two campaigns, two models, one daemon: each child sees only what its client sent."""
    reg = WorkerRegistry()
    runner = WorkerRunner(reg)
    common = {"mode": "env", "names": ["MAS_CTL_MODEL"]}
    gpt = run_benchmark_worker(
        reg,
        runner,
        {**common, "experiment_yaml": "a.yaml", "isolation": "process", "settings": {"MAS_CTL_MODEL": "gpt-4o"}},
    )
    gemma = run_benchmark_worker(
        reg,
        runner,
        {**common, "experiment_yaml": "b.yaml", "isolation": "process", "settings": {"MAS_CTL_MODEL": "gemma"}},
    )
    _wait(gpt)
    _wait(gemma)
    assert "MAS_CTL_MODEL=gpt-4o" in gpt.combined_stdout() and "gemma" not in gpt.combined_stdout()
    assert "MAS_CTL_MODEL=gemma" in gemma.combined_stdout() and "gpt-4o" not in gemma.combined_stdout()
    assert "settings" not in gpt.spec  # a record is shown to clients; the settings are not


def test_experiment_worker_with_a_cwd_runs_in_its_own_process_there(stub_entry, tmp_path) -> None:
    reg = WorkerRegistry()
    runner = WorkerRunner(reg)
    record = run_experiment_worker(
        reg,
        runner,
        {"experiment_yaml": "e.yaml", "mode": "env", "names": [], "cwd": str(tmp_path)},
    )
    _wait(record)
    out = record.combined_stdout()
    assert f"cwd={tmp_path.resolve()}" in out or f"cwd={tmp_path}" in out


def test_cancel_kills_the_child_process_group(stub_entry, tmp_path) -> None:
    reg = WorkerRegistry()
    runner = WorkerRunner(reg)
    pid_file = tmp_path / "grandchild.pid"
    record = run_benchmark_worker(
        reg, runner, {"experiment_yaml": "h.yaml", "mode": "hang", "pid_file": str(pid_file), "isolation": "process"}
    )
    deadline = time.time() + 20
    while time.time() < deadline and not (pid_file.exists() and pid_file.read_text().strip()):
        time.sleep(0.05)
    grandchild = int(pid_file.read_text())
    assert _alive(grandchild)
    runner.cancel(record.id)
    _wait(record)
    assert record.status == WorkerStatus.CANCELLED
    deadline = time.time() + 10
    while time.time() < deadline and _alive(grandchild):
        time.sleep(0.1)
    assert not _alive(grandchild)


def test_real_child_reports_logger_errors(tmp_path) -> None:
    """The real child entry: a missing experiment is logged into this record's stderr."""
    reg = WorkerRegistry()
    runner = WorkerRunner(reg)
    missing = tmp_path / "missing-experiment.yaml"
    record = run_benchmark_worker(
        reg, runner, {"experiment_yaml": str(missing), "isolation": "process", "fixture_env": {"PATH": "/usr/bin:/bin"}}
    )
    _wait(record, timeout=120)
    assert record.status == WorkerStatus.FAILED
    assert f"Experiment YAML not found: {missing}" in record.combined_stderr()


def test_socket_is_owner_only(tmp_path) -> None:
    import mas.lab.controller.daemon as daemon_mod

    path = Path("/tmp") / f"mas-ctl-test-{os.getpid()}.sock"  # AF_UNIX path length limit
    daemon_mod._shutdown.clear()
    thread = threading.Thread(target=daemon_mod._serve_socket, args=(path,), daemon=True)
    thread.start()
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not path.exists():
            time.sleep(0.02)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        daemon_mod._shutdown.set()
        thread.join(timeout=5)
        daemon_mod._shutdown.clear()
        path.unlink(missing_ok=True)


def test_controller_dir_is_owner_only(temp_mas_home) -> None:
    from mas.lab.controller import config as cfg

    cfg.ensure_mas_dirs()
    assert stat.S_IMODE(cfg.controller_dir().stat().st_mode) == 0o700
