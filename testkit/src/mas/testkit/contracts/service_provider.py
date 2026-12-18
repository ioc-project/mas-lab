#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The service provider conformance kit.

A service provider (``type: service``) is one kind of service the ctl service engine can run: ``prepare`` refuses a
spec it cannot run, ``start`` launches it, ``health`` is one readiness probe (and raises ``EarlyExit`` when the service
is gone), ``status`` says whether it runs now and ``stop`` stops it. It is built without arguments, and it never puts a
secret of the child's environment in its log or its errors.

The kit drives a provider with a tiny real command (a Python HTTP server on a free loopback port) in a temporary folder.
The ``compose`` provider needs docker and a compose project, which the kit does not build: its checks that start a
service are reported as not checked; ``prepare`` is checked for every provider.

Run it from the command line, ``mas-ctl verify --plugin service process``, or in pytest::

    class TestMyProvider(ServiceProviderConformance):
        plugin_class = MyProvider
"""

from __future__ import annotations

import contextlib
import inspect
import os
import signal
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

SECRET = "kit-secret-7f3a91c2d4"
_SERVER = (
    "import http.server, os; "
    "http.server.HTTPServer(('127.0.0.1', int(os.environ['PORT'])), http.server.SimpleHTTPRequestHandler)"
    ".serve_forever()"
)
_WITH_CHILD = (
    "import subprocess, sys, time; "
    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
    "print(p.pid, flush=True); time.sleep(30)"
)


def register() -> None:
    """The built-in providers live in ``mas-ctl``, not in a library: register them before anything looks them up."""
    from mas.ctl.service.providers import register_builtin_providers

    register_builtin_providers()


def load_target(target: str) -> tuple[type, str]:
    """A registered name (``process``, ``compose``) needs the built-in providers registered first."""
    if ":" not in target:
        register()
    from mas.testkit.validate import load_class_of

    return load_class_of(target, "service")


@dataclass
class ServiceProviderSubject:
    make: Callable[[], Any]
    name: str

    def is_compose(self) -> bool:
        from mas.ctl.service.providers import ComposeProvider

        return isinstance(self.make(), ComposeProvider)

    @contextlib.contextmanager
    def run(
        self,
        command: tuple[str, ...],
        *,
        health: bool = False,
        env: dict[str, str] | None = None,
        port: bool = True,
    ) -> Iterator[tuple[Any, Any, Any, Any]]:
        """``(provider, spec, handle, env_fn)`` in a temporary folder; the process group is stopped on the way out."""
        from mas.ctl.service.procs import allocate_loopback_port
        from mas.ctl.service.spec import Health, ServiceHandle, ServiceSpec

        provider = self.make()
        env = {"PATH": os.environ.get("PATH", ""), **(env or {})}
        with tempfile.TemporaryDirectory(prefix="mas-kit-service-") as folder:
            number = allocate_loopback_port() if port else None
            spec = ServiceSpec(
                name="kit",
                command=command,
                cwd=folder,
                port=number,
                health=Health(url=f"http://127.0.0.1:{number}/", timeout_s=5.0) if health else None,
                stop_grace_s=2.0,
            )
            handle = ServiceHandle(
                name="kit",
                port=number,
                command=command,
                data_dir=Path(folder),
                pidfile=Path(folder) / "kit.pid",
            )
            try:
                yield provider, spec, handle, lambda: dict(env)
            finally:
                if handle.pid is not None:
                    with contextlib.suppress(Exception):
                        provider.stop(spec, handle, lambda: dict(env), 1.0)
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(handle.pgid or handle.pid, signal.SIGKILL)


def _server() -> tuple[str, ...]:
    return (sys.executable, "-c", _SERVER)


def _wait(test: Callable[[], bool], seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if test():
            return True
        time.sleep(0.05)
    return test()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@invariant("SP-01", "prepare refuses a spec with nothing to run (no command, no compose file), before anything starts.")
def _prepare_refuses(s: ServiceProviderSubject) -> None:
    from mas.ctl.service.spec import ServiceError, ServiceHandle, ServiceSpec

    spec = ServiceSpec(name="kit", kind="compose" if s.is_compose() else "process")
    try:
        s.make().prepare(spec, ServiceHandle(name="kit"))
    except ServiceError:
        return
    raise AssertionError("prepare accepted a spec with no command and no compose file")


@invariant("SP-02", "It is built without arguments: a service provider is registered as a class and made with none.")
def _no_arguments(s: ServiceProviderSubject) -> None:
    provider = s.make()
    required = [
        name
        for name, p in inspect.signature(type(provider)).parameters.items()
        if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
    ]
    assert not required, f"its constructor needs {required}"


@invariant("SP-03", "After start, health becomes true for a service with an HTTP health URL.")
def _healthy(s: ServiceProviderSubject) -> None:
    with s.run(_server(), health=True) as (provider, spec, handle, env):
        provider.prepare(spec, handle)
        provider.start(spec, handle, env)
        assert _wait(lambda: provider.health(spec, handle)), "health never became true for a running HTTP server"


@invariant("SP-04", "status is true while the service runs and false after stop.")
def _status(s: ServiceProviderSubject) -> None:
    with s.run(_server(), health=True) as (provider, spec, handle, env):
        provider.prepare(spec, handle)
        provider.start(spec, handle, env)
        assert _wait(lambda: provider.health(spec, handle)), "the service did not become healthy"
        assert provider.status(spec, handle, env) is True, "status is not true while the service runs"
        provider.stop(spec, handle, env, 2.0)
        assert provider.status(spec, handle, env) is False, "status is still true after stop"


@invariant("SP-05", "stop is idempotent: a second stop does not raise, and every stop returns a bool.")
def _stop_twice(s: ServiceProviderSubject) -> None:
    with s.run(_server(), health=True) as (provider, spec, handle, env):
        provider.prepare(spec, handle)
        provider.start(spec, handle, env)
        assert _wait(lambda: provider.health(spec, handle)), "the service did not become healthy"
        first = provider.stop(spec, handle, env, 2.0)
        second = provider.stop(spec, handle, env, 2.0)
        assert isinstance(first, bool), f"the first stop returned {type(first).__name__}, not a bool"
        assert isinstance(second, bool), f"the second stop returned {type(second).__name__}, not a bool"


@invariant("SP-06", "stop ends the whole process group: a child the service spawned is gone too.")
def _group(s: ServiceProviderSubject) -> None:
    with s.run((sys.executable, "-c", _WITH_CHILD), port=False) as (provider, spec, handle, env):
        provider.prepare(spec, handle)
        provider.start(spec, handle, env)
        log = Path(handle.data_dir) / "fixture.log"
        assert _wait(lambda: log.exists() and log.read_text().strip().isdigit()), "the child did not report its pid"
        child = int(log.read_text().split()[0])
        try:
            assert _alive(child), "the spawned child is not running before stop"
            provider.stop(spec, handle, env, 2.0)
            assert _wait(lambda: not _alive(child), 3.0), "the child of the service survived stop"
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(child, signal.SIGKILL)


@invariant(
    "SP-07", "A service that exits before it is ready makes health raise EarlyExit; it never answers False forever."
)
def _early_exit(s: ServiceProviderSubject) -> None:
    from mas.ctl.service.spec import EarlyExit

    with s.run((sys.executable, "-c", "import sys; sys.exit(3)"), health=True) as (provider, spec, handle, env):
        provider.prepare(spec, handle)
        provider.start(spec, handle, env)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                ready = provider.health(spec, handle)
            except EarlyExit:
                return
            assert not ready, "health is true for a process that has exited"
            time.sleep(0.05)
        raise AssertionError("health kept returning False for a process that exited; it must raise EarlyExit")


@invariant("SP-08", "A secret in the environment of the service is never written to its log file or to an error text.")
def _no_leak(s: ServiceProviderSubject) -> None:
    from mas.ctl.service.spec import ServiceError

    secret_env = {"KIT_SECRET": SECRET}
    seen: list[str] = []
    with s.run((sys.executable, "-c", "import sys; print('bye'); sys.exit(1)"), env=secret_env) as (p, spec, h, env):
        p.prepare(spec, h)
        p.start(spec, h, env)
        _wait(lambda: h.proc is None or h.proc.poll() is not None)
        with contextlib.suppress(ServiceError):
            p.health(spec, h)
        with contextlib.suppress(Exception):
            p.stop(spec, h, env, 1.0)
        if h.log_path is not None and Path(h.log_path).exists():
            seen.append(Path(h.log_path).read_text(errors="replace"))
        try:
            p.health(spec, h)
        except ServiceError as exc:
            seen.append(str(exc))
    with s.run(("/nonexistent/kit-binary",), env=secret_env, port=False) as (p, spec, h, env):
        p.prepare(spec, h)
        try:
            p.start(spec, h, env)
        except ServiceError as exc:
            seen.append(str(exc))
        if h.log_path is not None and Path(h.log_path).exists():
            seen.append(Path(h.log_path).read_text(errors="replace"))
    assert not any(SECRET in text for text in seen), "a secret environment value reached the log or an error text"


def declared(s: ServiceProviderSubject) -> set[str]:
    """``process`` unless the provider is a compose provider: the kit starts a process, it builds no compose project."""
    try:
        return set() if s.is_compose() else {"process"}
    except Exception:  # noqa: BLE001  (a provider the kit cannot build is reported by SP-02, not hidden here)
        return set()


def run_invariants(subject: ServiceProviderSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("service_provider", declared(subject)))


class ServiceProviderConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> ServiceProviderSubject:
        return ServiceProviderSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("service_provider", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
