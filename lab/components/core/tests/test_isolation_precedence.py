#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

import click
import pytest
from mas.lab.cli.isolation import resolve_isolation


def _ws(tmp_path: Path, isolation: str | None) -> None:
    """A workspace whose ``runtime_refs`` names a RuntimeEngine file (with ``isolation`` when given)."""
    spec = f"  isolation: {isolation}\n" if isolation else "  stream: false\n"
    (tmp_path / "engine.yaml").write_text(
        f"apiVersion: infra/v1\nkind: RuntimeEngine\nmetadata: {{name: e}}\nspec:\n{spec}"
    )
    (tmp_path / "config.yaml").write_text("runtime_refs:\n  - engine.yaml\n")


def test_default_is_thread_without_a_runtime_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAS_RUNTIME_REFS", raising=False)
    (tmp_path / "config.yaml").write_text("{}\n")
    assert resolve_isolation(None, start=tmp_path) == "thread"


def test_runtime_engine_without_isolation_is_thread(tmp_path: Path) -> None:
    _ws(tmp_path, None)
    assert resolve_isolation(None, start=tmp_path) == "thread"


def test_runtime_engine_value_beats_default(tmp_path: Path) -> None:
    _ws(tmp_path, "process")
    assert resolve_isolation(None, start=tmp_path) == "process"


def test_runtime_ref_of_the_command_is_merged_last(tmp_path: Path) -> None:
    _ws(tmp_path, "process")
    (tmp_path / "later.yaml").write_text(
        "apiVersion: infra/v1\nkind: RuntimeEngine\nmetadata: {name: l}\nspec: {isolation: thread}\n"
    )
    assert resolve_isolation(None, runtime_refs=["later.yaml"], start=tmp_path) == "thread"


def test_cli_beats_runtime_engine(tmp_path: Path) -> None:
    _ws(tmp_path, "thread")
    assert resolve_isolation("process", start=tmp_path) == "process"


def test_invalid_value_is_refused(tmp_path: Path) -> None:
    _ws(tmp_path, "fork")
    with pytest.raises(click.ClickException, match="thread., .process"):
        resolve_isolation(None, start=tmp_path)
    with pytest.raises(click.ClickException):
        resolve_isolation("fork", start=tmp_path)


def test_inline_runtime_block_beats_runtime_ref_files(tmp_path: Path) -> None:
    _ws(tmp_path, "thread")
    (tmp_path / "config.yaml").write_text("runtime_refs: [engine.yaml]\nruntime:\n  isolation: process\n")
    assert resolve_isolation(None, start=tmp_path) == "process"


def test_cli_runtime_ref_beats_inline_runtime_block(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("runtime:\n  isolation: process\n")
    (tmp_path / "later.yaml").write_text(
        "apiVersion: infra/v1\nkind: RuntimeEngine\nmetadata: {name: l}\nspec: {isolation: thread}\n"
    )
    assert resolve_isolation(None, runtime_refs=["later.yaml"], start=tmp_path) == "thread"


def test_workspace_override_patches_the_inline_block(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("runtime:\n  isolation: thread\n")
    assert resolve_isolation(None, start=tmp_path, overrides=["workspace:runtime.isolation=process"]) == "process"
    assert resolve_isolation(None, start=tmp_path, overrides=["config:runtime.isolation=process"]) == "process"
    assert resolve_isolation("thread", start=tmp_path, overrides=["workspace:runtime.isolation=process"]) == "thread"
