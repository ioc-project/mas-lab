#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""scripts/changelog_merge.py folds one-line fragments into the Unreleased section and removes them."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("changelog_merge", ROOT / "scripts" / "changelog_merge.py")
assert _spec and _spec.loader
merge_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(merge_mod)

CHANGELOG = "# Changelog\n\n## Unreleased\n- old entry\n\n## 0.1\n- older\n"


def _repo(tmp_path: Path, **fragments: str) -> Path:
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    (tmp_path / "changelog.d" / "README.md").write_text("notes\n", encoding="utf-8")
    for name, text in fragments.items():
        (tmp_path / "changelog.d" / f"{name}.md").write_text(text, encoding="utf-8")
    return tmp_path


def test_fragments_go_on_top_of_unreleased_in_name_order_and_are_deleted(tmp_path):
    root = _repo(tmp_path, **{"b-two": "- two\n", "a-one": "- one\n"})
    assert merge_mod.main(["--root", str(root)]) == 0
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == (
        "# Changelog\n\n## Unreleased\n- one\n- two\n- old entry\n\n## 0.1\n- older\n"
    )
    assert [p.name for p in (root / "changelog.d").iterdir()] == ["README.md"]


def test_a_fragment_that_is_not_one_bullet_is_refused_and_nothing_changes(tmp_path):
    root = _repo(tmp_path, bad="- one\n- two\n")
    assert merge_mod.main(["--root", str(root)]) == 1
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG
    assert (root / "changelog.d" / "bad.md").exists()


def test_no_fragment_changes_nothing(tmp_path):
    root = _repo(tmp_path)
    assert merge_mod.main(["--root", str(root)]) == 0
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG


def test_a_changelog_without_the_heading_is_an_error():
    with pytest.raises(ValueError):
        merge_mod.merge("# nothing\n", ["- x"])


def test_the_fragments_of_the_repository_are_valid():
    assert merge_mod.main(["--check"]) == 0
