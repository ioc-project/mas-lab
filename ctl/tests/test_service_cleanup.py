#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run's services go away when the run ends: at exit, on a signal, and, after a kill, at the next start."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from click.testing import CliRunner
from mas.ctl.cli.commands.service import service_group
from mas.ctl.service.pidfiles import read_pidfile, reap_leftovers, write_compose_record, write_pidfile
from mas.ctl.service.procs import compose_down

SLEEP = (sys.executable, "-c", "import time; time.sleep(60)")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_gone(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def _run_child(tmp_path: Path, tail: str) -> subprocess.Popen[str]:
    """A process that starts one ``sleep`` service on an engine that stops its services at exit, prints the
    service's pid, then runs *tail*."""
    script = textwrap.dedent(
        f"""
        import os, sys, time
        from mas.ctl.service.engine import ServiceEngine
        from mas.ctl.service.spec import ServiceHandle, ServiceSpec
        engine = ServiceEngine({str(tmp_path / "root")!r}, base_env={{"PATH": os.environ["PATH"]}}, stop_on_exit=True)
        spec = ServiceSpec(name="svc", command={SLEEP!r}, keep_running=True)
        handle = ServiceHandle(name="svc", scope="run")
        engine.ensure(spec, handle)
        print(handle.pid, flush=True)
        {tail}
        """
    )
    return subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)


def _pid_of(child: subprocess.Popen[str]) -> int:
    assert child.stdout is not None
    return int(child.stdout.readline())


def test_services_stop_when_the_process_ends_normally(tmp_path: Path) -> None:
    child = _run_child(tmp_path, "pass")
    pid = _pid_of(child)
    child.wait(timeout=10)
    assert _wait_gone(pid)
    assert not (tmp_path / "root" / "run" / "svc.json").exists()


def test_services_stop_when_the_process_dies_of_an_error(tmp_path: Path) -> None:
    child = _run_child(tmp_path, "raise RuntimeError('boom')")
    pid = _pid_of(child)
    assert child.wait(timeout=10) != 0
    assert _wait_gone(pid)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_services_stop_on_term_and_hup(tmp_path: Path, sig: int) -> None:
    child = _run_child(tmp_path, "time.sleep(60)")
    pid = _pid_of(child)
    child.send_signal(sig)
    child.wait(timeout=10)
    assert child.returncode == -sig  # the signal still ends the process, as it would have
    assert _wait_gone(pid)


def test_a_killed_run_leaves_its_service_and_the_next_start_reaps_it(tmp_path: Path) -> None:
    child = _run_child(tmp_path, "time.sleep(60)")
    pid = _pid_of(child)
    child.kill()  # SIGKILL: nothing can run
    child.wait(timeout=10)
    assert _alive(pid)  # the crash left it behind
    root = tmp_path / "root"
    assert reap_leftovers(root) == ["svc"]  # the next batch (a new process) takes it down
    assert _wait_gone(pid)
    assert not (root / "run" / "svc.json").exists()


def test_a_service_of_a_run_still_going_is_not_a_leftover(tmp_path: Path) -> None:
    owner = subprocess.Popen(SLEEP)
    service = subprocess.Popen(SLEEP, start_new_session=True)
    try:
        path = tmp_path / "a" / "svc.json"
        write_pidfile(path, name="svc", pid=service.pid, pgid=service.pid, command=SLEEP)
        text = path.read_text().replace(f'"owner_pid": {os.getpid()}', f'"owner_pid": {owner.pid}')
        path.write_text(text)
        assert reap_leftovers(tmp_path) == [] and service.poll() is None and path.exists()
        assert reap_leftovers(tmp_path, names=["other"], force=True) == []  # not a name asked for
        assert reap_leftovers(tmp_path, force=True) == ["svc"]
        service.wait(timeout=5)
    finally:
        owner.kill()
        service.kill()


def test_a_compose_project_is_taken_down_by_name_and_its_record_goes(tmp_path: Path) -> None:
    path = tmp_path / "a" / "db.json"
    write_compose_record(path, name="db", project="mas-lab-svc-db")
    seen: list[str] = []
    assert reap_leftovers(tmp_path, down=lambda project, grace: seen.append(project) or True) == ["db"]
    assert seen == ["mas-lab-svc-db"] and not path.exists()


def test_a_compose_project_docker_will_not_take_down_keeps_its_record(tmp_path: Path) -> None:
    path = tmp_path / "a" / "db.json"
    write_compose_record(path, name="db", project="mas-lab-svc-db")
    assert reap_leftovers(tmp_path, down=lambda project, grace: False) == []
    record = read_pidfile(path)
    assert record is not None and record.kind == "compose" and record.project == "mas-lab-svc-db"


def test_a_compose_record_without_a_project_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "a" / "db.json"
    write_compose_record(path, name="db", project="p")
    path.write_text(path.read_text().replace('"project": "p"', '"project": ""'))
    assert read_pidfile(path) is None and not path.exists()


def test_compose_down_runs_docker_by_project_and_says_whether_it_worked(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0 if len(calls) == 1 else 1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert compose_down("p", 3.0) is True
    assert calls[0] == ["docker", "compose", "-p", "p", "down", "-t", "3"]
    assert compose_down("p") is False  # docker refused

    def missing(cmd, **kw):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", missing)
    assert compose_down("p") is False


def test_the_compose_provider_records_the_project_before_it_comes_up(tmp_path: Path, monkeypatch) -> None:
    from mas.ctl.service.engine import ServiceEngine
    from mas.ctl.service.spec import ServiceHandle, ServiceSpec

    root = tmp_path / "root"
    compose_file = tmp_path / "docker-compose.yaml"
    compose_file.write_text("services: {}\n")
    at_up: list[bool] = []

    def fake_run(cmd, **kw):
        if "up" in cmd:
            at_up.append((root / "run" / "db.json").is_file())
        return subprocess.CompletedProcess(cmd, 0, stdout="web\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    engine = ServiceEngine(root, base_env={"PATH": "/usr/bin"})
    spec = ServiceSpec(name="db", kind="compose", compose_file=str(compose_file))
    handle = ServiceHandle(name="db", scope="run")
    engine.ensure(spec, handle)
    assert at_up == [True]  # a crash during `up` would still have named the project
    engine.stop(spec, handle)
    assert not (root / "run" / "db.json").exists()


def test_the_service_command_lists_and_reaps(tmp_path: Path) -> None:
    service = subprocess.Popen(SLEEP, start_new_session=True)
    try:
        fixtures = tmp_path / ".environment" / "fixtures"
        write_pidfile(fixtures / "run" / "svc.json", name="svc", pid=service.pid, pgid=service.pid, command=SLEEP)
        write_compose_record(fixtures / "run" / "db.json", name="db", project="mas-lab-svc-db")
        runner = CliRunner()
        listed = runner.invoke(service_group, ["list", str(tmp_path)])
        assert listed.exit_code == 0
        assert f"svc: pid {service.pid} running" in listed.output
        assert "db: compose project mas-lab-svc-db" in listed.output
        stopped = runner.invoke(service_group, ["reap", str(tmp_path), "--force", "svc"])
        assert stopped.output.strip() == "stopped: svc"
        service.wait(timeout=5)
        assert (fixtures / "run" / "db.json").exists()  # only the name asked for
        assert (
            runner.invoke(service_group, ["reap", str(tmp_path), "--force", "nope"]).output.strip() == "nothing to stop"
        )
        empty = tmp_path / "empty"
        empty.mkdir()
        assert runner.invoke(service_group, ["list", str(empty)]).output.strip() == "no service recorded"
    finally:
        service.kill()
