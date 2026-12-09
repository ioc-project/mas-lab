#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host names the system plugins a spec implies; the runtime loads only what is named."""

from __future__ import annotations

from pathlib import Path

from mas.ctl.session.default_system_plugins import default_system_plugins, fill_system_plugins


def _skill(base: Path, name: str, *, scripts: bool = False) -> None:
    folder = base / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n# {name}\n", encoding="utf-8")
    if scripts:
        (folder / "scripts").mkdir()
        (folder / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")


def test_a_spec_that_implies_nothing_gets_nothing() -> None:
    assert default_system_plugins({}) == []
    assert default_system_plugins({"communication": {"receive_api": "on-delegation"}}) == []


def test_a_queueing_receive_api_names_the_inbox() -> None:
    assert default_system_plugins({"communication": {"receive_api": {"type": "tool"}}}) == ["inbox"]


def test_listed_skills_name_activate_skill_and_scripts_name_run_skill_script(tmp_path: Path) -> None:
    _skill(tmp_path, "plain")
    _skill(tmp_path, "scripted", scripts=True)
    assert default_system_plugins({"skills": ["plain"]}, skills_dir=tmp_path / "skills") == ["activate_skill"]
    assert default_system_plugins({"skills": ["scripted"]}, skills_dir=tmp_path / "skills") == [
        "activate_skill",
        "run_skill_script",
    ]
    assert "run_skill_script" in default_system_plugins({"skills": ["plain"]}, auto_inject_scripts=True)


def test_fill_writes_the_defaults_into_the_spec_and_leaves_named_ones_alone(tmp_path: Path) -> None:
    _skill(tmp_path, "scripted", scripts=True)
    doc = {"spec": {"skills": ["scripted"], "system_plugins": [{"activate_skill": {"enabled": False}}]}}
    added = fill_system_plugins(doc, skills_dir=tmp_path / "skills")
    assert added == ["run_skill_script"]
    assert doc["spec"]["system_plugins"] == [{"activate_skill": {"enabled": False}}, "run_skill_script"]
    assert fill_system_plugins(doc, skills_dir=tmp_path / "skills") == []


def test_compile_lists_the_default_plugins(tmp_path: Path) -> None:
    from mas.ctl.compile import fill_agent_defaults

    doc = {"kind": "Agent", "spec": {"communication": {"receive_api": "inbox"}}}
    assert "inbox" in fill_agent_defaults(doc, manifest_dir=tmp_path)["spec"]["system_plugins"]
