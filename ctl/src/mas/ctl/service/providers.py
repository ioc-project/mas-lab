#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The built-in service providers, ``process`` and ``compose``, registered under ``type: service``.

A library adds a kind the same way: a plugin row of type ``service`` whose class implements
:class:`~mas.ctl.service.spec.ServiceProvider` and takes no constructor arguments.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
from collections.abc import Mapping
from pathlib import Path
from urllib.error import HTTPError, URLError

from mas.ctl.service.pidfiles import is_ours, read_pidfile, write_compose_record, write_pidfile
from mas.ctl.service.procs import log_tail, stop_group
from mas.ctl.service.spec import SERVICE_TYPE, EarlyExit, EnvFn, ServiceError, ServiceHandle, ServiceSpec
from mas.runtime.secrets.transport import opener_for

logger = logging.getLogger(__name__)

COMPOSE_PROJECT_PREFIX = "mas-lab-svc"


def http_ready(spec: ServiceSpec, handle: ServiceHandle) -> bool:
    """One probe of the spec's health URL. Loopback probes bypass any proxy (``opener_for``)."""
    health = spec.health
    if health is None:
        return True
    url = health.url or f"http://{handle.host}:{handle.port}{health.path}"
    try:
        with opener_for(url).open(url, timeout=2) as resp:
            status = int(resp.status)
    except HTTPError as exc:
        status = int(exc.code)
    except (URLError, OSError):
        return False
    return status == health.expect_status if health.expect_status is not None else 200 <= status < 300


class ProcessProvider:
    """A command in its own session and process group, output to ``fixture.log``, recorded in a pidfile."""

    def prepare(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        if not handle.command:
            raise ServiceError(f"service {spec.name!r}: a process service needs a command")

    def start(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> None:
        env = dict(env())
        if handle.port is not None:
            env["PORT"] = str(handle.port)
        handle.log_path = (handle.data_dir or Path(".")) / "fixture.log"
        try:
            with handle.log_path.open("ab") as log:
                proc = subprocess.Popen(
                    list(handle.command),
                    cwd=spec.cwd or None,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except FileNotFoundError as exc:
            raise ServiceError(f"command not found ({exc}); is {handle.command[0]!r} installed?") from exc
        handle.proc = proc
        handle.pid = proc.pid
        handle.pgid = proc.pid  # start_new_session makes the child its own group leader
        if handle.pidfile is not None:
            write_pidfile(handle.pidfile, name=spec.name, pid=proc.pid, pgid=proc.pid, command=handle.command)

    def health(self, spec: ServiceSpec, handle: ServiceHandle) -> bool:
        proc = handle.proc
        if proc is not None and proc.poll() is not None:
            tail = log_tail(handle.log_path)
            raise EarlyExit(f"process exited with code {proc.returncode} before it was ready{tail}")
        return http_ready(spec, handle)

    def status(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> bool:
        if handle.pid is None:
            return False
        if handle.proc is not None and handle.proc.poll() is not None:
            return False
        try:
            os.kill(handle.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return True

    def stop(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn, grace_s: float) -> bool:
        pgid = (handle.pgid or handle.pid) if handle.pid is not None else None
        if pgid is None and handle.pidfile is not None:
            # Started by an earlier process: stop it only while the pid still runs the recorded command.
            record = read_pidfile(handle.pidfile)
            if record is not None and record.kind == "process" and is_ours(record.pid, record.command):
                pgid = record.pgid
            elif record is not None and record.kind == "process":
                logger.warning("service %r: pid %d is not this service any more, not signalled", spec.name, record.pid)
        if pgid is not None and (pgid <= 1 or pgid == os.getpgrp()):
            logger.warning("service %r: refusing to signal process group %s", spec.name, pgid)
            return False
        forced = stop_group(pgid, grace_s, proc=handle.proc)
        if handle.pidfile is not None:
            handle.pidfile.unlink(missing_ok=True)
        return forced


class ComposeProvider:
    """A ``docker compose`` project named ``mas-lab-svc-<name>``, brought up with ``--wait``."""

    @staticmethod
    def _compose(spec: ServiceSpec, handle: ServiceHandle, *args: str) -> list[str]:
        return ["docker", "compose", "-p", handle.project, "-f", spec.compose_file, *args]

    @staticmethod
    def _run(cmd: list[str], env: Mapping[str, str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(cmd, env=dict(env), capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ServiceError(f"{' '.join(cmd[:3])} failed: {exc}") from exc

    def prepare(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        if not spec.compose_file or not Path(spec.compose_file).exists():
            raise ServiceError(f"service {spec.name!r}: compose file not found: {spec.compose_file or '(none)'}")
        handle.project = f"{COMPOSE_PROJECT_PREFIX}-{spec.name}"

    def start(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> None:
        info = self._run(["docker", "info"], env())
        if info.returncode != 0:
            raise ServiceError(f"docker is not available (exit {info.returncode})")
        # Host directories a compose file bind-mounts, named by ``*_DIR`` variables.
        for key, value in spec.env.items():
            if key.endswith("_DIR") and isinstance(value, str) and value:
                Path(value).mkdir(parents=True, exist_ok=True)
        if handle.pidfile is not None:  # before `up`, so a crash during it still leaves the project named
            write_compose_record(handle.pidfile, name=spec.name, project=handle.project)
        wait = int(spec.params.get("wait_timeout_s", 120))
        up = self._run(
            self._compose(spec, handle, "up", "-d", "--wait", "--wait-timeout", str(wait)), env(), timeout=wait + 60
        )
        if up.returncode != 0:
            raise ServiceError(f"docker compose up failed (exit {up.returncode}):\n{up.stderr[:600]}")
        handle.launched = True

    def health(self, spec: ServiceSpec, handle: ServiceHandle) -> bool:
        return http_ready(spec, handle)

    def status(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> bool:
        if not spec.compose_file or not Path(spec.compose_file).exists():
            return False
        handle.project = handle.project or f"{COMPOSE_PROJECT_PREFIX}-{spec.name}"
        ps = self._run(self._compose(spec, handle, "ps", "--services", "--filter", "status=running"), env())
        return bool(ps.stdout.strip())

    def stop(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn, grace_s: float) -> bool:
        if not spec.compose_file or not Path(spec.compose_file).exists():
            return False
        handle.project = handle.project or f"{COMPOSE_PROJECT_PREFIX}-{spec.name}"
        down = self._run(
            self._compose(spec, handle, "down", "-t", str(int(max(1, grace_s)))), env(), timeout=grace_s + 60
        )
        if down.returncode != 0:
            raise ServiceError(f"docker compose down failed (exit {down.returncode})")
        if handle.pidfile is not None:
            handle.pidfile.unlink(missing_ok=True)
        return False


_BUILTINS = (("process", ProcessProvider), ("compose", ComposeProvider))
_register_lock = threading.Lock()


def register_builtin_providers() -> None:
    """Register ``process`` and ``compose`` in the runtime plugin registry as ``type: service`` rows.

    Idempotent, and repeated after a registry snapshot restore: a row that is gone is added again.
    """
    from mas.runtime.registry import PluginEntry, VariantInfo, get_registry

    registry = get_registry()
    with _register_lock:
        registry.register_type(SERVICE_TYPE)
        for name, cls in _BUILTINS:
            urn = f"mas.{SERVICE_TYPE}.{name}"
            if registry.get_entry(urn) is not None:
                continue
            registry.register(
                PluginEntry(
                    urn=urn,
                    description=f"The built-in {name} service provider.",
                    shortcuts=[name],
                    variants={"builtin": VariantInfo(module=__name__, class_name=cls.__name__)},
                    attributes={"plugin_type": SERVICE_TYPE},
                )
            )
