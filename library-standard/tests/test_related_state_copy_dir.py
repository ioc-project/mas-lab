#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""copy_dir related state: it captures every file under its root and says it leaves nothing out."""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.plugins.related_state.copy_dir import CopyDirRelatedState


def test_copy_dir_declares_that_it_ignores_nothing(tmp_path: Path) -> None:
    # kills: a store that leaves files out without saying so
    store = CopyDirRelatedState(tmp_path / "root", tmp_path / "cache")
    assert store.ignored == ()
