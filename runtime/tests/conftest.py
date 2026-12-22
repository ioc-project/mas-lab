#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pytest configuration for runtime tests."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

# pytest runtime/tests does not load repo-root tests/conftest.py.
os.environ.pop("MAS_LIBRARY_PATHS", None)
os.environ.pop("MAS_WORKSPACE_ROOT", None)


def pytest_addoption(parser):
    parser.addoption(
        "--kernel-cassette",
        default="check",
        choices=("check", "record", "off"),
        help="what a kernel does under a test is compared with its cassette (check), written to it (record) or not "
        "watched (off); a test without a cassette is not checked",
    )
    parser.addoption(
        "--kernel-cassette-dir",
        default=str(Path(__file__).with_name("cassettes")),
        help="where the cassettes are read or written (default: runtime/tests/cassettes)",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "no_cassette: the test builds its own cassette tape; the autouse one stays off")


@pytest.fixture(autouse=True)
def _clear_library_discovery_caches():
    """Reset the lru_cache-memoized library/catalog discovery helpers.

    ``mas.library_roots``/``mas.library_catalog`` memoize ``library.yaml``
    parses and app/dataset indices keyed by resolved root path (see
    ``clear_library_discovery_cache`` / ``clear_catalog_discovery_cache``).
    Different tests normally use distinct ``tmp_path`` roots so this would
    not matter, but a test that writes a library dir, resolves it, then
    rewrites the same path and resolves again must still see the change —
    clear before and after every test so no run starts or ends with a
    stale entry.
    """
    from mas.library_catalog import clear_catalog_discovery_cache
    from mas.library_roots import clear_library_discovery_cache, unregister_lab_dirs
    from mas.runtime.registry.bootstrap import clear_library_plugin_registration

    clear_catalog_discovery_cache()
    clear_library_discovery_cache()
    unregister_lab_dirs()
    clear_library_plugin_registration()
    yield
    clear_catalog_discovery_cache()
    clear_library_discovery_cache()
    unregister_lab_dirs()
    clear_library_plugin_registration()


@pytest.fixture(autouse=True)
def _unbind_record_plugins():
    """A test that subscribes an observability plugin and never closes it must not leave it bound for the next test.

    ``publish_record`` delivers to every plugin still bound in the process, so a plugin that a test left behind would
    be called by whatever test runs after it (the machine kit's hashed-files check saw its emitter run).
    """
    from mas.runtime.boundary.obs import records

    before = tuple(records._bound.get())
    before_process = list(records._bound_process)
    yield
    records._bound.set(before)
    records._bound_process[:] = before_process


@pytest.fixture(autouse=True)
def _isolate_workspace_root(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep runtime tests off the developer's workspace and sibling worktrees.

    ``pytest runtime/tests`` does not load repo-root ``tests/conftest.py``,
    so without this the suite reads ``~/.config/mas`` and ``MAS_LIBRARY_PATHS``.
    """
    monkeypatch.delenv("MAS_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("MAS_LIBRARY_PATHS", raising=False)
    xdg = tmp_path_factory.mktemp("xdg-runtime")
    for name in ("config", "data", "cache", "state"):
        (xdg / name).mkdir()
    (xdg / "config" / "mas").mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg / "state"))


@pytest.fixture
def require_samples_library() -> None:
    """Skip when the ``samples`` manifest library entry point is not installed."""
    from mas.runtime.package_refs import resolve_library_scheme_root

    assert resolve_library_scheme_root("samples") is not None, "samples library not installed"


@pytest.fixture(autouse=True)
def _restore_model_catalog_aliases() -> Any:
    """Setting up an infra teaches the process-wide model catalog its aliases: give the catalog back after each test, so
    no test sees an alias another one registered."""
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    catalog = default_model_catalog()
    saved, models = dict(catalog._alias_index), dict(catalog.models)
    yield
    catalog._alias_index.clear()
    catalog._alias_index.update(saved)
    catalog.models.clear()
    catalog.models.update(models)


@pytest.fixture(autouse=True)
def _no_step_trace_left_on():
    """A kernel built with ``machine_events`` turns the step events on for the process: no test leaves them on for the
    next one (a cassette is taken by its own listener)."""
    yield
    from mas.runtime.machines import trace

    if trace.enabled():
        trace.set_trace(None)


@pytest.fixture(autouse=True)
def _kernel_cassette(request):
    """Hold the kernel to its cassette: the stream of a test is the oracle of a change of the kernel (see
    ``mas.testkit.machines.cassette``). Off the hot path unless a cassette exists or one is being recorded."""
    mode = request.config.getoption("--kernel-cassette")
    if mode == "off" or request.node.get_closest_marker("no_cassette"):
        yield
        return
    from mas.testkit.machines.cassette import Tape, find, path_for

    directory = Path(request.config.getoption("--kernel-cassette-dir"))
    golden = find(directory, request.node.nodeid) if mode == "check" else None
    if mode == "check" and golden is None:
        yield
        return
    with Tape() as tape:
        yield
    if not tape.cassette.lines:
        return
    if mode == "record":
        file = path_for(directory, request.node.nodeid)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(tape.cassette.dump(), encoding="utf-8")
        return
    bad = tape.cassette.differences(golden)
    if bad:
        pytest.fail("the kernel no longer gives the cassette stream:\n" + "\n".join(bad), pytrace=False)
