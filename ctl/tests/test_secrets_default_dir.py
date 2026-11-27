#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where the file store lives when a config does not say: the user folder, with the old workspace store kept."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.ctl.secrets.migrate import has_secrets_block, make_secrets_explicit, secrets_block_text
from mas.ctl.secrets.store import secrets_dir_from_workspace


@pytest.fixture
def xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return tmp_path / "xdg" / "mas" / "secrets"


def _ws(root: Path, **block) -> SimpleNamespace:
    return SimpleNamespace(root=root, _data={"secrets": block} if block else {})


def test_no_config_value_means_the_user_folder(xdg: Path, tmp_path: Path) -> None:
    # Kills: the default staying <workspace>/.mas/secrets (a store per checkout).
    assert secrets_dir_from_workspace(_ws(tmp_path / "w")) == xdg


def test_an_existing_workspace_store_keeps_working_until_a_user_store_exists(xdg: Path, tmp_path: Path) -> None:
    # Kills: an upgrade silently looking in an empty folder (deployments, docker with the mounted store).
    legacy = tmp_path / "w" / ".mas" / "secrets"
    legacy.mkdir(parents=True)
    assert secrets_dir_from_workspace(_ws(tmp_path / "w")) == legacy.resolve()
    xdg.mkdir(parents=True)
    assert secrets_dir_from_workspace(_ws(tmp_path / "w")) == xdg


def test_an_explicit_dir_always_wins(xdg: Path, tmp_path: Path) -> None:
    (tmp_path / "w" / ".mas" / "secrets").mkdir(parents=True)
    assert secrets_dir_from_workspace(_ws(tmp_path / "w", dir="keys")) == (tmp_path / "w" / "keys").resolve()


def test_making_secrets_explicit_writes_every_value_and_keeps_a_copy(xdg: Path, tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mas_ctl:\n  trace: summary\n", encoding="utf-8")
    assert make_secrets_explicit(cfg, xdg, write=True)
    text = cfg.read_text(encoding="utf-8")
    assert has_secrets_block(text) and "store: file" in text and "allow_loose_permissions: false" in text
    assert text.startswith("mas_ctl:\n  trace: summary\n")
    assert (tmp_path / "config.yaml.bak").read_text(encoding="utf-8") == "mas_ctl:\n  trace: summary\n"
    assert not make_secrets_explicit(cfg, xdg, write=True)  # already explicit: nothing to do


def test_the_block_text_uses_home_relative_paths(tmp_path: Path) -> None:
    assert "dir: ~/.config/mas/secrets" in secrets_block_text(Path.home() / ".config" / "mas" / "secrets")
