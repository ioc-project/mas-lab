#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Edges of the skill plugins: an unreadable path, an empty relative path, a state with no skills map, auto-load."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from agentskills.registry import SkillRecord, SkillRegistry
from mas.library.skills.plugins.gov_skill_allowed_tools import SkillAllowedToolsPlugin
from mas.library.skills.plugins.plugin_skills_langchain import LangChainSkillPlugin
from mas.library.skills.plugins.sk_catalog import attach_skill_catalog_plugin
from mas.library.skills.plugins.sk_shell import RunSkillScriptPlugin
from mas.library.skills.plugins.sk_tools import SkillToolsPlugin
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.contracts.session_handles import SessionHandles
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision


def _record(tmp_path: Path, name: str = "my-skill", tools: list[str] | None = None) -> SkillRegistry:
    skill_dir = tmp_path / name
    (skill_dir / "scripts").mkdir(parents=True)
    md = skill_dir / "SKILL.md"
    md.write_text(f"---\nname: {name}\ndescription: d.\n---\n# {name}\n", encoding="utf-8")
    reg = SkillRegistry()
    reg.register(SkillRecord(name=name, description="d.", path=md, allowed_tools=tools or []))
    return reg


def test_a_state_with_no_skills_map_restricts_nothing() -> None:
    # kills: a kernel state that never held a skill map being read as one with every tool refused
    plugin = SkillAllowedToolsPlugin()
    intent = EgressIntentView(op="TOOL_CALL", destructive=False, correlation_id=1, tool_name="anything")
    decision = plugin.evaluate_egress(intent, config=KernelConfig(agent_id="a1"))
    assert decision[0] == GovDecision.ALLOW


def test_a_config_with_no_state_restricts_nothing() -> None:
    # kills: a config without kernel state crashing the restriction lookup
    plugin = SkillAllowedToolsPlugin()
    intent = EgressIntentView(op="TOOL_CALL", destructive=False, correlation_id=1, tool_name="anything")
    assert plugin.evaluate_egress(intent, config=SimpleNamespace(agent_id="a1"))[0] == GovDecision.ALLOW


def test_a_listed_match_that_is_the_skill_directory_itself_is_not_a_resource(tmp_path: Path) -> None:
    # kills: the skill directory (an empty relative path) listed as a resource with a key of ""
    with patch("deepagents.backends.FilesystemBackend"), patch("deepagents.middleware.skills._list_skills"):
        plugin = LangChainSkillPlugin(base_dir=tmp_path)
    plugin._skill_meta = {"my-skill": {"path": "/skills/my-skill/SKILL.md"}}
    backend = MagicMock()
    backend.glob.return_value = SimpleNamespace(
        error=None,
        matches=[
            {"path": "/skills/my-skill/"},
            {"path": "/skills/my-skill/SKILL.md"},
            {"path": "/skills/my-skill/scripts/main.py"},
        ],
    )
    plugin._backend = backend
    resources = plugin._list_resources("my-skill")
    assert list(resources) == ["scripts/main.py"]


def test_auto_load_activates_every_skill_with_its_allowed_tools(tmp_path: Path) -> None:
    # kills: auto-loaded skills activated without the tool list their record declares
    skill_dir = tmp_path / "linter"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: linter\ndescription: Lints.\nallowed-tools: python bash\n---\n# Lint\nRun it.\n",
        encoding="utf-8",
    )
    ctx = SimpleNamespace(handles=SessionHandles())
    plugin = attach_skill_catalog_plugin(
        ctx, {"spec": {"skills": ["linter"]}}, tmp_path, auto_load=True, pin_activated=True
    )
    assert plugin is not None
    view = ctx.handles.skill_session_state
    assert "linter" in view.activated_names()
    declared = tuple(plugin.registry.all()[0].allowed_tools or ())
    assert view.activated["linter"].allowed_tools == declared


def test_a_script_path_the_system_cannot_stat_is_reported_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # kills: an OSError from the file check escaping the tool as a crash
    reg = _record(tmp_path)
    ctx = SimpleNamespace(handles=SessionHandles(skill_registry=reg, session_id="s1"))
    real = Path.is_file

    def flaky(self: Path) -> bool:
        if self.name == "ghost.py":
            raise OSError("File name too long")
        return real(self)

    monkeypatch.setattr(Path, "is_file", flaky)
    result = RunSkillScriptPlugin().on_execute_tool(
        "run_skill_script", {"skill": "my-skill", "script": "ghost.py"}, ctx=ctx
    )
    assert "error" in result and "available_scripts" in result


def test_a_file_path_the_system_cannot_stat_is_reported_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # kills: an OSError from the file check escaping the read tool as a crash
    reg = _record(tmp_path)
    ctx = SimpleNamespace(handles=SessionHandles(skill_registry=reg))
    real = Path.is_file

    def flaky(self: Path) -> bool:
        if self.name == "ghost.md":
            raise OSError("File name too long")
        return real(self)

    monkeypatch.setattr(Path, "is_file", flaky)
    result = SkillToolsPlugin().on_execute_tool("read_skill_file", {"skill": "my-skill", "path": "ghost.md"}, ctx=ctx)
    assert "not found" in result["error"]
