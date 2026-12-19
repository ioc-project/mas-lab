#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``slim-node`` service provider: command and health wiring, and one real node through the service engine."""

from __future__ import annotations

import os
import socket
import sys
import time
from pathlib import Path

import pytest
from library_ioa.plugins.slim.node import main as node_main
from library_ioa.plugins.slim.node_service import SlimNodeProvider
from mas.ctl.service.engine import ServiceEngine
from mas.ctl.service.spec import Health, ServiceError, ServiceHandle, ServiceSpec

BASE = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}


class _FakeProcess:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def prepare(self, spec, handle):
        self.calls.append(("prepare", handle.command))

    def health(self, spec, handle):
        self.calls.append(("health", spec.health))
        return True


def _provider(fake: _FakeProcess) -> SlimNodeProvider:
    provider = SlimNodeProvider.__new__(SlimNodeProvider)
    provider._process = fake
    return provider


def test_prepare_builds_the_node_command_from_the_port() -> None:
    fake, handle = _FakeProcess(), ServiceHandle(name="node", port=46357)
    _provider(fake).prepare(ServiceSpec(name="node", kind="slim-node"), handle)
    assert handle.command == (sys.executable, "-m", "library_ioa.plugins.slim.node", "--listen", "127.0.0.1:46357")
    own = ("x", "--listen", "127.0.0.1:1")
    handle = ServiceHandle(name="node", command=own, port=9)
    _provider(fake).prepare(ServiceSpec(name="node", kind="slim-node"), handle)
    assert handle.command == own and handle.port == 9 and fake.calls[-1] == ("prepare", own)


def test_prepare_takes_the_probe_address_from_the_command() -> None:
    fake = _FakeProcess()
    handle = ServiceHandle(name="node", command=("x", "--listen", "127.0.0.1:4321"))
    _provider(fake).prepare(ServiceSpec(name="node", kind="slim-node"), handle)
    assert (handle.host, handle.port) == ("127.0.0.1", 4321)
    handle = ServiceHandle(name="node", command=("x", "--listen", "nope"))
    _provider(fake).prepare(ServiceSpec(name="node", kind="slim-node"), handle)
    assert handle.port is None


def test_prepare_refuses_a_spec_with_no_command_and_no_port() -> None:
    with pytest.raises(ServiceError, match="needs a command or a port"):
        _provider(_FakeProcess()).prepare(ServiceSpec(name="node", kind="slim-node"), ServiceHandle(name="node"))


def test_health_is_a_tcp_connect_after_the_process_check() -> None:
    fake, provider = _FakeProcess(), None
    provider = _provider(fake)
    spec = ServiceSpec(name="node", kind="slim-node", health=Health(url="tcp://x"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        handle = ServiceHandle(name="node", port=listener.getsockname()[1])
        assert provider.health(spec, handle) is True
    assert provider.health(spec, handle) is False  # nothing listens any more
    assert fake.calls[0] == ("health", None)  # the HTTP probe is switched off for the process check


def test_a_plain_node_off_loopback_is_refused() -> None:
    with pytest.raises(SystemExit):
        node_main(["--listen", "0.0.0.0:1"])


@pytest.mark.slim
def test_real_node_through_the_service_engine(tmp_path: Path) -> None:
    pytest.importorskip("slim_bindings")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    engine = ServiceEngine(tmp_path / "root", base_env=BASE)
    spec = ServiceSpec(
        name="node",
        kind="slim-node",
        port=port,
        health=Health(url="tcp://127.0.0.1", timeout_s=20),
        env={"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},  # the suite's own import path, for the child
    )
    handle = ServiceHandle(name="node", scope="run")
    engine.ensure(spec, handle)
    pid, pidfile = handle.pid, handle.pidfile
    try:
        assert handle.port == port and pidfile.is_file()
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    finally:
        engine.release(spec, handle)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert not pidfile.exists()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)
