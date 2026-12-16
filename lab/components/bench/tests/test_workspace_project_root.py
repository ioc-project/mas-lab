#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Lab-side walks use the shared project-root helper; hidden folders are not part of a lab."""

from mas.lab.benchmark.cli.export_import import _find_workspace_root, _is_collectable_source_path
from mas.lab.workspace import find_workspace_root, project_workspace_root


def test_lab_walks_stop_at_home_and_find_the_marker(tmp_path, monkeypatch):
    home = tmp_path / "home"
    lab = home / "lab"
    deep = lab / "experiments" / "e"
    deep.mkdir(parents=True)
    (tmp_path / "config.yaml").write_text("paths: {}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MAS_WORKSPACE_ROOT", raising=False)
    assert project_workspace_root(deep) is None
    assert find_workspace_root(deep) is None
    assert _find_workspace_root(deep) is None
    (lab / "config.yaml").write_text("paths: {}\n", encoding="utf-8")
    assert project_workspace_root(deep) == lab.resolve()
    assert _find_workspace_root(deep) == lab.resolve()


def test_hidden_directories_are_not_collected(tmp_path):
    root = tmp_path / "lab"
    (root / "configs" / ".hidden").mkdir(parents=True)
    (root / "configs" / "ok").mkdir(parents=True)
    hidden = root / "configs" / ".hidden" / "a.yaml"
    shown = root / "configs" / "ok" / "a.yaml"
    for f in (hidden, shown):
        f.write_text("a: 1\n", encoding="utf-8")
    root = root.resolve()
    assert _is_collectable_source_path(shown, workspace_root=root)
    assert not _is_collectable_source_path(hidden, workspace_root=root)


def test_hidden_directories_are_not_collected_without_a_lab_root(tmp_path):
    from mas.lab.benchmark.cli.export_import import _iter_allowed_source_files

    base = tmp_path / "loose"
    for name in (".git", ".hg", ".idea", ".github", "ok"):
        (base / name).mkdir(parents=True)
        (base / name / "a.yaml").write_text("a: 1\n", encoding="utf-8")
    base = base.resolve()
    assert not _is_collectable_source_path(base / ".idea" / "a.yaml", workspace_root=None, hidden_base=base)
    assert not _is_collectable_source_path(base / ".git" / "a.yaml", workspace_root=None, hidden_base=base)
    assert _is_collectable_source_path(base / "ok" / "a.yaml", workspace_root=None, hidden_base=base)
    files = _iter_allowed_source_files(base, workspace_root=None)
    assert [f.relative_to(base).as_posix() for f in files] == ["ok/a.yaml"]
