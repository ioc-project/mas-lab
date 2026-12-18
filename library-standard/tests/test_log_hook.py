#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``log`` lifecycle hook writes one line per event, at the level of its row."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from mas.library.standard.plugins.hooks.log_hook import LogHook
from mas.runtime.registry import get_registry


def _ctx(params: dict, binding: object | None, log: logging.Logger) -> SimpleNamespace:
    return SimpleNamespace(hook_id="trace", params=params, binding=binding, log=log)


def test_it_logs_the_event_and_the_agent(caplog: pytest.LogCaptureFixture) -> None:
    log = logging.getLogger("test.log_hook")
    with caplog.at_level(logging.DEBUG, logger="test.log_hook"):
        LogHook().on("exposure.opened", _ctx({}, SimpleNamespace(agent_id="a"), log))
        LogHook().on("run.ended", _ctx({"level": "warning"}, None, log))
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.INFO, "hook trace: exposure.opened [a]"),
        (logging.WARNING, "hook trace: run.ended"),
    ]


def test_it_has_nothing_to_check_and_is_registered_as_a_lifecycle_hook() -> None:
    assert LogHook().check(object(), {}) == []
    registry = get_registry()
    registry.register_type("lifecycle_hook")
    assert registry.resolve_by_type("lifecycle_hook", "log").load_class() is LogHook
