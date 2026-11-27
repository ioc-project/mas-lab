#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A long home directory still gets a controller socket that binds; an explicit path that is too long says so."""

from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest
from mas.lab.controller import config as cfg
from mas.lab.controller import daemon
from mas.runtime import hostenv


@pytest.fixture
def long_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ("h" * 90)
    home.mkdir()
    monkeypatch.setattr(hostenv, "get", lambda name, default=None: {"MAS_HOME": str(home)}.get(name, default))
    return home


def test_a_short_home_keeps_the_socket_in_the_mas_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path("/tmp/mas-short-home")  # not under pytest's long temp dir
    monkeypatch.setattr(hostenv, "get", lambda name, default=None: {"MAS_HOME": str(home)}.get(name, default))
    assert cfg.socket_path() == home / "controller.sock"


def test_a_long_home_gets_a_short_stable_socket_path_that_binds(long_home: Path) -> None:
    assert len(os.fsencode(long_home / "controller.sock")) > cfg.UNIX_SOCKET_MAX
    path = cfg.socket_path()
    assert len(os.fsencode(path)) <= cfg.UNIX_SOCKET_MAX and path == cfg.socket_path()
    cfg.check_socket_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(path))  # the call that raised `AF_UNIX path too long`
    finally:
        server.close()
        path.unlink(missing_ok=True)


def test_an_explicit_path_that_is_too_long_is_refused_with_the_way_out(tmp_path: Path) -> None:
    too_long = tmp_path / ("s" * 100) / "c.sock"
    with pytest.raises(RuntimeError, match="MAS_CONTROLLER_SOCKET"):
        daemon._serve_socket(too_long)
