#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The bench runner loads a checkpoint in one place: the session manager, which restores the plugin maps too."""

from __future__ import annotations

import inspect

from mas.ctl.benchmark import runner


def test_the_runner_never_loads_a_checkpoint_into_an_instance_by_itself() -> None:
    """Kills: a kernel-only ``instance.load_checkpoint(...)`` on one path (the MAS one), which skips every map."""
    source = inspect.getsource(runner)
    assert ".load_checkpoint(" not in source
    assert source.count("session_manager.restore_checkpoint(") == 1  # shared by the single-agent and MAS paths
