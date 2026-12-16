#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A project is a lab: the directory with config.yaml. Walks stop at it or at the home directory."""

from pathlib import Path

from mas.runtime.workspace_config import find_project_root, find_workspace_file, project_ancestors


def _env(monkeypatch, home):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("MAS_WORKSPACE_ROOT", raising=False)


def test_walk_never_includes_home_or_above(tmp_path, monkeypatch):
    home = tmp_path / "home"
    deep = home / "a" / "b"
    deep.mkdir(parents=True)
    _env(monkeypatch, home)
    dirs = project_ancestors(deep)
    assert dirs == [deep.resolve(), (home / "a").resolve()]


def test_start_at_home_is_a_project_only_when_home_holds_the_marker(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _env(monkeypatch, home)
    assert project_ancestors(home) == [] and find_project_root(home) is None
    (home / "config.yaml").write_text("paths: {}\n", encoding="utf-8")
    assert project_ancestors(home) == [home.resolve()]
    assert find_project_root(home) == home.resolve()
    deep = home / "a" / "b"
    deep.mkdir(parents=True)
    assert find_project_root(deep) == home.resolve()  # a lab with config.yaml right in $HOME is found


def test_parent_config_above_home_is_ignored(tmp_path, monkeypatch):
    home = tmp_path / "home"
    proj = home / "proj"
    proj.mkdir(parents=True)
    (tmp_path / "config.yaml").write_text("paths: {}\n", encoding="utf-8")
    _env(monkeypatch, home)
    assert find_project_root(proj) is None
    assert find_workspace_file(proj) is None


def test_marker_directory_is_the_project_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    lab = home / "labs" / "demo"
    deep = lab / "x" / "y"
    deep.mkdir(parents=True)
    (lab / "config.yaml").write_text("paths: {}\n", encoding="utf-8")
    _env(monkeypatch, home)
    assert find_project_root(deep) == lab.resolve()
    assert find_workspace_file(deep) == (lab / "config.yaml").resolve()


def test_start_outside_home_stops_at_the_nearest_marker(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside" / "p"
    outside.mkdir(parents=True)
    (tmp_path / "config.yaml").write_text("paths: {}\n", encoding="utf-8")
    _env(monkeypatch, home)
    assert find_project_root(outside) == tmp_path.resolve()
    (tmp_path / "outside" / "config.yaml").write_text("paths: {}\n", encoding="utf-8")
    assert find_project_root(outside) == (tmp_path / "outside").resolve()  # the nearest, not the one above it
    assert project_ancestors(outside) == [outside.resolve(), (tmp_path / "outside").resolve()]


def test_the_walk_never_reaches_the_filesystem_root(tmp_path, monkeypatch):
    # Kills: a walk from outside home ending at "/", so a stray /config.yaml or /app/config.yaml became a project.
    home = tmp_path / "home"
    home.mkdir()
    _env(monkeypatch, home)
    for directory in project_ancestors(tmp_path / "nowhere"):
        assert directory.parent != directory
    assert project_ancestors(Path("/")) == []
