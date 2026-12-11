#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A restore that fails part-way leaves the workspace as it was, and restoring again finishes it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from mas.library.standard.plugins.related_state.copy_dir import CopyDirRelatedState


def _files(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def test_copy_dir_restore_failing_at_the_swap_keeps_the_workspace(tmp_path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("saved")
    plugin = CopyDirRelatedState(ws, tmp_path / "cache")
    ref = plugin.capture("s")
    (ws / "a.txt").write_text("later")
    (ws / "b.txt").write_text("extra")
    before = _files(ws)

    real = os.rename
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:  # the move of the copy into place
            raise OSError(5, "injected")
        return real(src, dst)

    monkeypatch.setattr(os, "rename", flaky)
    with pytest.raises(OSError):
        plugin.restore("s", ref)
    monkeypatch.setattr(os, "rename", real)
    assert _files(ws) == before
    plugin.restore("s", ref)
    assert _files(ws) == {"a.txt": "saved"}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cache", "ws"]
