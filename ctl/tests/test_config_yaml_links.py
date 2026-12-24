#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Documented ``config.yaml`` keys that the loaders read: flavour, dotenv name, user-file keys, override text."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.ctl.env import load_dotenv
from mas.ctl.session.flavour import resolve_session_flavour
from mas.ctl.validate import validate_data
from mas.ctl.workspace.config import WorkspaceConfig


def _ws(tmp_path: Path, config: str) -> WorkspaceConfig:
    (tmp_path / "config.yaml").write_text(config)
    return WorkspaceConfig.load(tmp_path)


def test_accessors_read_the_keys(tmp_path: Path) -> None:
    ws = _ws(tmp_path, "mas_ctl: {flavour: prod, env: .env.lab}\nmas_lab: {benchmark_flavour: local}\n")
    assert (ws.flavour, ws.dotenv_name, ws.benchmark_flavour) == ("prod", ".env.lab", "local")
    empty = _ws(tmp_path, "mas_ctl: {}\n")
    assert (empty.flavour, empty.dotenv_name, empty.benchmark_flavour) == (None, None, None)


def test_flavour_key_is_the_default_and_the_flag_wins(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("mas_ctl: {flavour: prod}\n")
    from_config = resolve_session_flavour(None, search_dirs=[tmp_path])
    assert from_config == resolve_session_flavour("prod")
    assert resolve_session_flavour("local", search_dirs=[tmp_path]) == resolve_session_flavour("local")
    (tmp_path / "config.yaml").write_text("mas_ctl: {}\n")
    assert resolve_session_flavour(None, search_dirs=[tmp_path]) == resolve_session_flavour("local")


def test_dotenv_name_is_read_before_the_default(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("mas_ctl: {env: .env.lab}\n")
    (tmp_path / ".env.lab").write_text("A=1\n")
    (tmp_path / ".env").write_text("A=2\n")
    assert load_dotenv(cwd=tmp_path) == (tmp_path / ".env.lab").resolve()
    (tmp_path / ".env.lab").unlink()
    assert load_dotenv(cwd=tmp_path) == (tmp_path / ".env").resolve()


def test_user_file_keys_and_dead_keys_in_the_schema() -> None:
    user = {
        "apiVersion": "mas.config/v1",
        "kind": "UserConfig",
        "default_infra": "standard:production",
        "default_runtime": "x",
        "default_pipeline": ["standard:llm-cache"],
        "cache_dir": "~/c",
        "runs_dir": "~/r",
        "labs_dir": "~/l",
    }
    assert validate_data(user, kind="config").ok
    assert not validate_data({"mas_lab": {"flavour": "local"}}, kind="config").ok  # nothing reads it: refused
    assert not validate_data({"mas_ctl": {"kernel": "x"}}, kind="config").ok
    assert _ws_runtime_id({"mas_ctl": {"kernel": "x"}}) is None


def _ws_runtime_id(data: dict) -> str | None:
    return WorkspaceConfig(data).runtime_id


def test_override_error_names_the_path_without_the_workspace_root() -> None:
    with pytest.raises(ValueError, match=r"'\.mas_ctl\.bogus'"):
        WorkspaceConfig({"mas_ctl": {}}).with_cli_overrides(["workspace:mas_ctl.bogus=1"])
