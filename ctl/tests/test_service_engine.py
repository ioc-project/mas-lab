#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The service engine: one lifecycle for process and compose services, one pidfile layout, one reaper."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mas.ctl.service.engine import ServiceEngine
from mas.ctl.service.env import build_env, export_env, exported_env, job_exports
from mas.ctl.service.pidfiles import reap_leftovers, write_pidfile
from mas.ctl.service.procs import command_digest
from mas.ctl.service.providers import ComposeProvider
from mas.ctl.service.spec import Health, ServiceError, ServiceHandle, ServiceSpec

BASE = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
SLEEP = (sys.executable, "-c", "import time; time.sleep(60)")
WEB = (sys.executable, "-m", "http.server", "{port}", "--bind", "127.0.0.1")


def _engine(tmp_path: Path, events: list | None = None, **kw) -> ServiceEngine:
    emit = (lambda *a: events.append(a[0])) if events is not None else None
    return ServiceEngine(tmp_path / "root", base_env=BASE, emit=emit, **kw)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_process_service_lifecycle_pidfile_events_and_refcount(tmp_path: Path) -> None:
    events: list[str] = []
    engine = _engine(tmp_path, events)
    spec = ServiceSpec(name="web", command=WEB, port="auto", health=Health(path="/", timeout_s=10))
    handle = ServiceHandle(name="web", scope="run")
    render = lambda part: part.replace("{port}", str(handle.port))  # noqa: E731
    engine.ensure(spec, handle, render=render)
    engine.ensure(spec, handle, render=render)  # a second holder joins, nothing restarts
    assert handle.refs == 2 and handle.port and handle.pid == handle.pgid
    assert handle.pidfile == engine.root / "run" / "web.json" and handle.pidfile.is_file()
    assert handle.log_path == engine.root / "run" / "web" / "fixture.log"
    pid = handle.pid
    assert engine.release(spec, handle) is False and _alive(pid)
    assert engine.release(spec, handle) is True
    time.sleep(0.1)
    assert not _alive(pid) and not handle.pidfile.exists() and not handle.started
    assert events == ["starting", "ready", "stopped"]


def test_keep_running_survives_release_but_not_force(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    spec = ServiceSpec(name="s", command=SLEEP, keep_running=True)
    handle = ServiceHandle(name="s", scope="batch")
    engine.ensure(spec, handle)
    assert engine.release(spec, handle) is False and handle.started
    engine.close_all()
    assert handle.started
    engine.close_all(force=True)
    assert not handle.started


def test_a_failed_start_leaves_no_process_and_no_pidfile(tmp_path: Path) -> None:
    engine = _engine(tmp_path, noun="fixture")
    spec = ServiceSpec(name="bad", command=SLEEP, port="auto", health=Health(path="/", timeout_s=0.3))
    handle = ServiceHandle(name="bad", scope="run")
    with pytest.raises(ServiceError, match="fixture 'bad' failed to start.*timed out"):
        engine.ensure(spec, handle)
    assert handle.pidfile is not None and not handle.pidfile.exists() and handle.pid is None and not handle.started


def test_a_port_taken_between_free_and_bound_gets_one_retry(tmp_path: Path, monkeypatch) -> None:
    from mas.ctl.service import engine as engine_module

    ports = iter([40001, 40002])
    monkeypatch.setattr(engine_module, "allocate_loopback_port", lambda: next(ports))
    spec = ServiceSpec(
        name="d", command=(sys.executable, "-c", "raise SystemExit(3)"), port="auto", health=Health(path="/")
    )
    handle = ServiceHandle(name="d", scope="run")
    with pytest.raises(ServiceError, match="exited with code 3"):
        _engine(tmp_path).ensure(spec, handle)
    assert next(ports, None) is None  # both numbers were used, and no third


def test_stop_never_signals_init_or_its_own_group(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    spec = ServiceSpec(name="x", command=SLEEP)
    for group in (0, 1, os.getpgrp()):
        handle = ServiceHandle(name="x", scope="run", started=True, pid=os.getpid(), pgid=group)
        engine.stop(spec, handle)


def test_stop_always_honours_a_record_only_while_it_names_the_same_command(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    spec = ServiceSpec(name="svc", command=("sleep", "31"))
    bystander = subprocess.Popen(["sleep", "32"], start_new_session=True)
    try:
        handle = ServiceHandle(name="svc", scope=".services")
        engine._bind_paths(spec, handle)
        write_pidfile(handle.pidfile, name="svc", pid=bystander.pid, pgid=bystander.pid, command=("sleep", "31"))
        engine.stop(spec, handle, always=True)
        time.sleep(0.2)
        assert bystander.poll() is None and not handle.pidfile.exists()
    finally:
        bystander.kill()
        bystander.wait()


def test_wait_healthy_reports_a_timeout_when_asked(tmp_path: Path) -> None:
    spec = ServiceSpec(name="h", health=Health(url="http://127.0.0.1:9/health"))
    assert _engine(tmp_path).wait_healthy(spec, ServiceHandle(name="h"), timeout_s=0.1) is False


class _Ok:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_health_wait_probes_quickly_first_and_backs_off(monkeypatch, tmp_path: Path) -> None:
    """A ready local service must not cost a full second; a service that never comes is given up at the deadline."""
    from types import SimpleNamespace
    from urllib.error import URLError

    from mas.ctl.service import engine as engine_module
    from mas.ctl.service import providers

    calls = {"n": 0}
    pauses: list[float] = []

    def flaky(url, timeout):
        calls["n"] += 1
        if calls["n"] < 4:
            raise URLError("not yet")
        return _Ok()

    monkeypatch.setattr(providers, "opener_for", lambda url: SimpleNamespace(open=flaky))
    monkeypatch.setattr(engine_module.time, "sleep", pauses.append)
    spec = ServiceSpec(name="h", health=Health(url="http://127.0.0.1:1/health"))
    assert _engine(tmp_path).wait_healthy(spec, ServiceHandle(name="h"), timeout_s=30)
    assert len(pauses) == 3 and pauses[0] <= 0.01 and pauses == sorted(pauses)

    def refuse(url, timeout):
        raise URLError("down")

    clock = {"t": 0.0}
    monkeypatch.setattr(providers, "opener_for", lambda url: SimpleNamespace(open=refuse))
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(engine_module.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    assert _engine(tmp_path).wait_healthy(spec, ServiceHandle(name="h"), timeout_s=3) is False
    assert clock["t"] <= 3.0 + 1e-9


def test_reaper_kills_a_leftover_of_either_layout_and_spares_a_recycled_pid(tmp_path: Path) -> None:
    root = tmp_path / "root"
    ours = subprocess.Popen(["sleep", "41"], start_new_session=True)
    legacy = subprocess.Popen(["sleep", "42"], start_new_session=True)
    other = subprocess.Popen(["sleep", "43"], start_new_session=True)
    try:
        write_pidfile(root / "a" / "ours.json", name="ours", pid=ours.pid, pgid=ours.pid, command=("sleep", "41"))
        write_pidfile(root / "a" / "other.json", name="other", pid=other.pid, pgid=other.pid, command=("sleep", "99"))
        old = tmp_path / "out" / ".services"
        old.mkdir(parents=True)
        (old / "old.pid").write_text(f'{legacy.pid} {legacy.pid} ["sleep", "42"]\n', encoding="utf-8")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not all(_command(p.pid) for p in (ours, legacy, other)):
            time.sleep(0.05)
        assert sorted(reap_leftovers(root, legacy_roots=(old,))) == ["old", "ours"]
        ours.wait(timeout=5)
        legacy.wait(timeout=5)
        assert other.poll() is None  # same pid, other command: not signalled
        assert not any(root.glob("*/*.json")) and not list(old.glob("*.pid"))
    finally:
        for proc in (ours, legacy, other):
            proc.kill()
            proc.wait()


def _command(pid: int) -> bool:
    from mas.ctl.service.procs import command_of

    return any("sleep" in part for part in command_of(pid))


def test_a_digest_that_does_not_match_the_command_is_never_signalled(tmp_path: Path) -> None:
    victim = subprocess.Popen(["sleep", "44"], start_new_session=True)
    try:
        path = tmp_path / "root" / "a" / "v.json"
        write_pidfile(path, name="v", pid=victim.pid, pgid=victim.pid, command=("sleep", "44"))
        text = path.read_text().replace(command_digest(("sleep", "44")), "sha256:forged")
        path.write_text(text)
        assert reap_leftovers(tmp_path / "root") == [] and victim.poll() is None and not path.exists()
    finally:
        victim.kill()
        victim.wait()


def test_the_reaper_reaches_nested_scopes_and_leaves_other_json_alone(tmp_path: Path) -> None:
    root = tmp_path / "root"
    nested = subprocess.Popen(["sleep", "45"], start_new_session=True)
    try:
        write_pidfile(
            root / "s" / "item" / "r1" / "n.json", name="n", pid=nested.pid, pgid=nested.pid, command=("sleep", "45")
        )
        foreign = root / "s" / "item" / "r1" / "n" / "data.json"  # a service's own data, inside its data directory
        foreign.parent.mkdir(parents=True)
        foreign.write_text('{"pid": 1}', encoding="utf-8")
        planted = root / "s" / "item" / "r1" / "n" / "n.json"  # a signed record inside the data directory
        write_pidfile(planted, name="n", pid=nested.pid, pgid=nested.pid, command=("sleep", "45"))
        garbage = root / "s" / "notes.json"
        garbage.write_text("not json", encoding="utf-8")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not _command(nested.pid):
            time.sleep(0.05)
        assert reap_leftovers(root) == ["n"]
        nested.wait(timeout=5)
        assert foreign.exists() and garbage.exists() and planted.exists()
    finally:
        nested.kill()
        nested.wait()


def test_stop_group_collects_the_child_it_stops(tmp_path: Path) -> None:
    from mas.ctl.service.procs import stop_group

    for _ in range(8):
        proc = subprocess.Popen(list(SLEEP), start_new_session=True)
        time.sleep(0.05)
        stop_group(proc.pid, 2.0, proc=proc)
        assert proc.returncode is not None  # not left a zombie for the caller's next liveness check


def test_build_env_is_an_allowlist_and_a_secret_reaches_the_child_only() -> None:
    base = {"PATH": "/bin", "HTTPS_PROXY": "http://p", "OPENAI_API_KEY": "host", "KEEP": "1"}
    full = build_env(ServiceSpec(name="a", passthrough=("KEEP",), env={"MODE": "x"}), base)
    assert full == {"PATH": "/bin", "HTTPS_PROXY": "http://p", "KEEP": "1", "MODE": "x"}
    assert build_env(ServiceSpec(name="a", env_mode="minimal"), base) == {"PATH": "/bin"}


def test_exports_belong_to_one_job() -> None:
    import threading

    seen: dict[str, str] = {}

    def job(name: str, value: str) -> None:
        with job_exports():
            export_env({"SVC_X": value})
            barrier.wait()  # both jobs hold their export at the same time
            seen[name] = exported_env()["SVC_X"]

    barrier = threading.Barrier(2)
    threads = [threading.Thread(target=job, args=(n, v)) for n, v in (("a", "1"), ("b", "2"))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert seen == {"a": "1", "b": "2"}
    assert "SVC_X" not in exported_env()


def test_providers_come_from_the_plugin_registry_by_type_service(tmp_path: Path) -> None:
    from mas.runtime.registry import PluginEntry, VariantInfo, get_registry

    class Echo:
        started: list[str] = []

        def prepare(self, spec, handle): ...
        def start(self, spec, handle, env):
            Echo.started.append(spec.name)

        def health(self, spec, handle):
            return True

        def status(self, spec, handle, env):
            return True

        def stop(self, spec, handle, env, grace_s):
            return False

    urn = "mas.service.echo_test"
    get_registry().register(
        PluginEntry(
            urn=urn,
            shortcuts=["echo_test"],
            variants={"builtin": VariantInfo(module=__name__, class_name="_Echo")},
            attributes={"plugin_type": "service"},
        )
    )
    globals()["_Echo"] = Echo
    try:
        engine = _engine(tmp_path)
        engine.ensure(ServiceSpec(name="e", kind="echo_test"), ServiceHandle(name="e", scope="x"))
        assert Echo.started == ["e"]
        with pytest.raises(ServiceError, match="unknown service kind 'nope'"):
            engine.provider("nope")
    finally:
        get_registry().unregister(urn)


def test_compose_waits_for_health_and_down_has_a_timeout(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="web\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    compose_file = tmp_path / "docker-compose.yaml"
    compose_file.write_text("services: {}\n")
    spec = ServiceSpec(name="db", kind="compose", compose_file=str(compose_file))
    engine = _engine(tmp_path)
    handle = ServiceHandle(name="db", scope=".services")
    engine.ensure(spec, handle)
    engine.stop(spec, handle)
    up = next(c for c in calls if "up" in c)
    down = next(c for c in calls if "down" in c)
    assert "--wait" in up and up[up.index("-p") + 1] == "mas-lab-svc-db"
    assert "-t" in down
    assert calls[0] == ["docker", "info"]


def test_compose_without_a_compose_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ServiceError, match="compose file not found"):
        ComposeProvider().prepare(
            ServiceSpec(name="x", kind="compose", compose_file=str(tmp_path / "no.yaml")), ServiceHandle()
        )


def test_sigterm_group_kill_reaches_a_grandchild(tmp_path: Path) -> None:
    marker = tmp_path / "gc.pid"
    code = (
        "import subprocess,sys,time;"
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']);"
        f"open({str(marker)!r},'w').write(str(p.pid));"
        "time.sleep(60)"
    )
    engine = _engine(tmp_path)
    spec = ServiceSpec(name="g", command=(sys.executable, "-c", code))
    handle = ServiceHandle(name="g", scope="run")
    engine.ensure(spec, handle)
    deadline = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    grandchild = int(marker.read_text())
    engine.release(spec, handle)
    time.sleep(0.2)
    assert not _alive(grandchild)  # the group, not only the leader, was signalled


def test_a_stopped_service_takes_its_exports_back() -> None:
    from mas.ctl.service.env import export_env, exported_env, job_exports, release_env

    with job_exports():
        export_env({"A": "1", "B": "2"})
        release_env(["A"])
        assert exported_env() == {"B": "2"}
