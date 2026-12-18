#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The contract of the service engine: what a service is, what a running one holds, what a provider does."""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

# The plugin type a provider registers under (``type: service`` in a library manifest).
SERVICE_TYPE = "service"


class ServiceError(RuntimeError):
    """A service did not start, did not become healthy, or could not be stopped."""


class EarlyExit(ServiceError):
    """The service process ended before it became ready."""


@dataclass(frozen=True)
class Health:
    """An HTTP readiness probe: ``url`` as given, or ``http://<host>:<port><path>`` once the port is known.

    ``expect_status`` is one exact status; ``None`` accepts any 2xx.
    """

    url: str = ""
    path: str = "/health"
    timeout_s: float = 15.0
    expect_status: int | None = None


@dataclass(frozen=True)
class ServiceSpec:
    """What to run. ``kind`` names the provider; ``params`` is for a provider's own settings."""

    name: str
    kind: str = "process"
    command: tuple[str, ...] = ()  # each part may hold ``{port}``-style placeholders the caller's ``render`` fills
    compose_file: str = ""  # absolute path (kind compose)
    cwd: str = ""
    env: Mapping[str, Any] = field(default_factory=dict)  # plain strings or SecretRefs, revealed into the child only
    env_mode: Literal["inherit", "minimal"] = "inherit"  # what of the base environment the child may see
    passthrough: tuple[str, ...] = ()  # base environment keys let through on top of that
    port: int | Literal["auto"] | None = None
    health: Health | None = None
    clock_path: str = ""  # a clock-bound service takes ``POST <path>`` ``{"now": s}``
    stop_grace_s: float = 5.0
    keep_running: bool = False
    required: bool = False  # a caller that tolerates failure (a pipeline step) raises instead
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class ServiceHandle:
    """What one running service holds. The caller creates it (and keeps the reference count in ``refs``)."""

    name: str = ""
    scope: str = ""
    host: str = "127.0.0.1"
    port: int | None = None
    pid: int | None = None
    pgid: int | None = None
    project: str = ""  # compose project
    command: tuple[str, ...] = ()
    pidfile: Path | None = None
    data_dir: Path | None = None
    log_path: Path | None = None
    proc: subprocess.Popen[bytes] | None = None
    started: bool = False
    launched: bool = False
    refs: int = 0
    lock: threading.RLock = field(default_factory=threading.RLock)


EnvFn = Callable[[], Mapping[str, str]]  # the child's environment, built (secrets revealed) only when asked


class ServiceProvider(Protocol):
    """One kind of service. The engine owns ports, pidfiles, events and retries; a provider owns the mechanism.

    A provider is registered under ``type: service`` (see :mod:`mas.ctl.service.providers`) and is built
    without arguments. ``env()`` is the child's whole environment, secrets revealed; a callable, so a kind that has
    no use for it (a stop, a step) never reveals a secret.
    """

    def prepare(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        """Refuse a spec this kind cannot run, before anything starts."""

    def start(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> None:
        """Launch it and set ``handle`` (pid, pgid, project, ...). Raise :class:`ServiceError` on failure."""

    def health(self, spec: ServiceSpec, handle: ServiceHandle) -> bool:
        """One readiness probe. Raise :class:`EarlyExit` when the service is gone."""

    def status(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> bool:
        """Is it running now?"""

    def stop(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn, grace_s: float) -> bool:
        """Stop it. True when it had to be forced."""
