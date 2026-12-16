#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host loader's ``system_tools=`` argument still works and warns once, with its registry text."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from mas.library.standard.plugins.tools.local import load_local_tool_provider
from mas.runtime.deprecation import reset_deprecation_warnings


def test_system_tools_argument_loads_and_warns_once(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    reset_deprecation_warnings()
    with caplog.at_level(logging.WARNING, logger="mas.runtime"):
        local = load_local_tool_provider([], tmp_path, system_tools=["inform_user"])
        load_local_tool_provider([], tmp_path, system_tools=["inform_user"])
    assert "inform_user" in local.system_plugins.tool_names()
    assert caplog.text.count("system_tools= argument") == 1
    assert "Pass system_plugins=" in caplog.text
