#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pytest configuration for ctl tests."""

from pathlib import Path
from typing import Any

import pytest

collect_ignore = ["pending_port"]


@pytest.fixture(autouse=True)
def _run_in_a_scratch_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Commands write their run output (``traces/``) under the working directory: it is the test's own, never
    the checkout."""
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)


@pytest.fixture(autouse=True)
def _isolate_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not read the developer's XDG config or MAS_INFRA_REFS."""
    xdg = tmp_path / "xdg-config"
    (xdg / "mas").mkdir(parents=True, exist_ok=True)
    (xdg / "mas" / "config.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("MAS_INFRA_REFS", raising=False)


@pytest.fixture(autouse=True)
def _fresh_notices() -> None:
    """Each test sees the warnings it causes, not the ones an earlier test already printed."""
    from mas.ctl.session.notices import reset_notices

    reset_notices()


@pytest.fixture(autouse=True)
def _no_slim_settle_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake node needs no time to propagate subscriptions."""
    try:
        from library_ioa.plugins.slim.actor import ConnectionActor
    except ImportError:  # library-ioa is not installed: no SLIM node to wait for
        return

    monkeypatch.setattr(ConnectionActor, "SUBSCRIBE_SETTLE_S", 0.0)
    monkeypatch.setattr(ConnectionActor, "ROUTE_SETTLE_S", 0.0)


@pytest.fixture(autouse=True)
def _clear_library_discovery_caches():
    """Reset the lru_cache-memoized library/catalog discovery helpers.

    See ``runtime/tests/conftest.py`` for the full rationale: these caches
    are keyed by resolved root path, so a test that writes a library dir,
    resolves it, then rewrites the same path must still see the change.
    """
    from mas.library_catalog import clear_catalog_discovery_cache
    from mas.library_roots import clear_library_discovery_cache

    clear_catalog_discovery_cache()
    clear_library_discovery_cache()
    yield
    clear_catalog_discovery_cache()
    clear_library_discovery_cache()


@pytest.fixture(scope="session", autouse=True)
def _path_probe_plugin():
    from mas.runtime.registry import register_plugin, unregister_plugin
    from path_probe_plugin import PathProbe

    urn = "mas.gov.test_path_probe"
    register_plugin(urn, PathProbe, shortcuts=["path_probe"], attributes={"plugin_type": "governance"})
    yield
    unregister_plugin(urn)


_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRACKED_RUN_FILES = (_REPO_ROOT / "traces" / "events.jsonl", _REPO_ROOT / "ctl" / "traces" / "events.jsonl")


def _fingerprint() -> list[bytes | None]:
    return [path.read_bytes() if path.exists() else None for path in _TRACKED_RUN_FILES]


@pytest.fixture(autouse=True)
def _leave_tracked_run_files_alone():
    """A test must write its run output under ``tmp_path``, never the checkout's own ``traces/``."""
    before = _fingerprint()
    yield
    if _fingerprint() != before:
        for path, content in zip(_TRACKED_RUN_FILES, before, strict=True):
            if content is not None:
                path.write_bytes(content)  # put it back so one offender does not hide the rest
        pytest.fail("this test wrote to the checkout's traces/events.jsonl: give it an output directory under tmp_path")


@pytest.fixture(autouse=True)
def _restore_model_catalog_aliases() -> Any:
    """Setting up an infra teaches the process-wide model catalog its aliases: give the catalog back after each test, so
    no test sees an alias another one registered."""
    from mas.runtime.contracts.model_catalog import current_catalog

    catalog = current_catalog()
    saved, models = dict(catalog._alias_index), dict(catalog.models)
    yield
    catalog._alias_index.clear()
    catalog._alias_index.update(saved)
    catalog.models.clear()
    catalog.models.update(models)


@pytest.fixture
def monkeypatch(monkeypatch):
    """``setenv`` / ``delenv`` of a run key also reach the run settings, as the CLI read would."""
    import os

    from mas.runtime import settings

    monkeypatch.setattr(settings, "_DEFAULT", settings._DEFAULT)  # put back at teardown
    set_env, del_env = monkeypatch.setenv, monkeypatch.delenv

    def setenv(name, value, prepend=None):
        set_env(name, value, prepend)
        settings.install_default(settings.from_host(os.environ))

    def delenv(name, raising=True):
        del_env(name, raising)
        settings.install_default(settings.from_host(os.environ))

    monkeypatch.setenv, monkeypatch.delenv = setenv, delenv
    return monkeypatch
