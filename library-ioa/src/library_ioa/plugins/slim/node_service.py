#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``slim-node``: a SLIM node as a service (``type: service``), for a ``ServiceBundle`` with ``backend: slim-node``.

The node is the process of :mod:`library_ioa.plugins.slim.node`. The mechanism (own process group, ``fixture.log``,
pidfile, stop) is the built-in ``process`` provider's, looked up in the plugin registry; this class adds the command
and a TCP readiness probe, since a node speaks no HTTP.
"""

from __future__ import annotations

import socket
import sys
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from mas.ctl.service.spec import ServiceError

if TYPE_CHECKING:
    from mas.ctl.service.spec import EnvFn, ServiceHandle, ServiceSpec


class SlimNodeProvider:
    def __init__(self) -> None:
        from mas.runtime.registry import get_registry

        info = get_registry().resolve_by_type("service", "process")
        if info is None:
            raise RuntimeError("slim-node needs the 'process' service provider")
        self._process: Any = info.load_class()()

    def prepare(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        """Refuse a spec with nothing to say where the node listens: a ``command`` (its ``--listen`` gives the
        probe address) or a port (the node's command is built from it)."""
        handle.host = "127.0.0.1"
        if not handle.command:
            if handle.port is None:
                raise ServiceError(f"service {spec.name!r}: a slim-node service needs a command or a port")
            handle.command = (
                sys.executable,
                "-m",
                "library_ioa.plugins.slim.node",
                "--listen",
                f"{handle.host}:{handle.port}",
            )
        elif handle.port is None and (listen := _listen_of(handle.command)) is not None:
            handle.host, handle.port = listen
        self._process.prepare(spec, handle)

    def start(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> None:
        self._process.start(spec, handle, env)

    def health(self, spec: ServiceSpec, handle: ServiceHandle) -> bool:
        """The process still runs (``EarlyExit`` otherwise) and its port accepts a connection."""
        self._process.health(replace(spec, health=None), handle)
        try:
            socket.create_connection((handle.host, int(handle.port or 0)), timeout=1).close()
        except OSError:
            return False
        return True

    def status(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> bool:
        return bool(self._process.status(spec, handle, env))

    def stop(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn, grace_s: float) -> bool:
        return bool(self._process.stop(spec, handle, env, grace_s))

    @staticmethod
    def endpoint(handle: ServiceHandle) -> str:
        """The ``url`` of a ``protocol: slim`` infra row for this node."""
        return f"http://{handle.host}:{handle.port}"


def _listen_of(command: tuple[str, ...]) -> tuple[str, int] | None:
    """The ``HOST:PORT`` after ``--listen`` in ``command``, if there is one."""
    for flag, value in zip(command, command[1:], strict=False):
        if flag == "--listen":
            host, _, port = value.rpartition(":")
            return (host or "127.0.0.1", int(port)) if port.isdigit() else None
    return None
