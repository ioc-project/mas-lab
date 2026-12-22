#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What discovery does with a collision, extra skill fields, a library-scoped ref and the end of the ancestor walk."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from agentskills import Discovery
from agentskills.discovery import skill_name_variants
from agentskills.spec import skill_refs_from_manifest

SKILL = """---
name: {name}
description: A skill with extra fields.
tags: [alpha, beta]
metadata:
  owner: team-a
  empty: ""
allowed_tools: [read_file, " grep "]
---
Body.
"""


def _write(root: Path, name: str, text: str = SKILL) -> None:
    folder = root / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text.format(name=name), encoding="utf-8")


def test_a_skill_keeps_its_metadata_pairs_and_its_trimmed_allowed_tools(tmp_path: Path) -> None:
    _write(tmp_path, "rich")
    record = Discovery(manifest_skills=["rich"], base_dir=tmp_path).discover().get("rich")
    assert record is not None
    assert record.metadata == (("owner", "team-a"),)  # a pair with an empty value is left out
    assert record.allowed_tools == ("read_file", "grep")
    assert record.tags == ("alpha", "beta")


def test_a_second_ref_to_the_same_skill_is_a_collision_the_first_one_wins(tmp_path: Path, caplog) -> None:
    _write(tmp_path, "dup")
    with caplog.at_level(logging.WARNING):
        registry = Discovery(manifest_skills=["dup", "skills/dup"], base_dir=tmp_path).discover()
    assert registry.get("dup") is not None
    assert any("Skill collision: dup" in r.message for r in caplog.records)


def test_a_library_scoped_ref_is_not_resolved_locally(tmp_path: Path, caplog) -> None:
    _write(tmp_path, "local")
    with caplog.at_level(logging.WARNING):
        registry = Discovery(manifest_skills=["@lib/local"], base_dir=tmp_path).discover()
    assert registry.get("local") is None
    assert any("Skill ref not found: @lib/local" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    ("ref", "variants_include"),
    [("skills/foo-bar", "foo_bar"), ("global/foo_bar", "foo-bar"), ("/skills/foo/", "foo")],
)
def test_the_name_variants_of_a_ref_drop_the_namespace_prefix(ref: str, variants_include: str) -> None:
    assert variants_include in skill_name_variants(ref)


def test_the_ancestor_walk_stops_after_the_depth_it_is_given(tmp_path: Path) -> None:
    _write(tmp_path, "far")
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    assert Discovery(manifest_skills=["far"], base_dir=deep, ancestor_walk_depth=0).discover().get("far") is None
    assert Discovery(manifest_skills=["far"], base_dir=deep, ancestor_walk_depth=None).discover().get("far") is not None


def test_a_skill_outside_the_project_and_the_home_is_builtin(tmp_path: Path, monkeypatch) -> None:
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    discovery = Discovery(manifest_skills=[], base_dir=project)
    assert discovery._classify_scope(tmp_path / "elsewhere" / "SKILL.md") == "builtin"
    assert discovery._classify_scope(project / "skills" / "x" / "SKILL.md") == "project"
    assert discovery._classify_scope(home / ".mas" / "skills" / "x" / "SKILL.md") == "user"


@pytest.mark.parametrize(
    ("manifest", "refs"),
    [
        (None, []),
        ({}, []),
        ({"spec": None}, []),
        ({"spec": {"skills": []}}, []),
        ({"spec": {"skills": "not-a-list"}}, []),
        ({"spec": {"skills": ["a", "", "b", 3]}}, ["a", "b", "3"]),
    ],
)
def test_the_skill_refs_of_a_manifest_are_the_non_empty_entries_of_spec_skills(manifest, refs) -> None:
    assert skill_refs_from_manifest(manifest) == refs
