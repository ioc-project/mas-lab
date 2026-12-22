#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Regression tests: a skill's ``allowed-tools`` restricts the model while the skill is active."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from agentskills.registry import SkillRecord, SkillRegistry
from mas.library.skills.lib.session import SkillSessionState
from mas.library.skills.plugins.gov_skill_allowed_tools import SkillAllowedToolsPlugin
from mas.library.skills.plugins.sk_tools import SkillToolsPlugin
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.contracts.session_handles import SessionHandles
from mas.runtime.edge.gov_chain import GovernancePluginChain, evaluate_egress_at_chokepoint
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.state.registry import bind_stateful


def _registry(tmp_path: Path, skills: dict[str, tuple[str, ...]]) -> SkillRegistry:
    reg = SkillRegistry()
    for name, tools in skills.items():
        skill_dir = tmp_path / name
        skill_dir.mkdir()
        md = skill_dir / "SKILL.md"
        md.write_text(f"---\nname: {name}\ndescription: d.\n---\n# {name}\n", encoding="utf-8")
        reg.register(SkillRecord(name=name, description="d.", path=md, allowed_tools=tools))
    return reg


class _Session:
    """One agent session: the real skill tools, the real session state, the kernel config the chain reads."""

    def __init__(self, tmp_path: Path, skills: dict[str, tuple[str, ...]], **plugin_args: object) -> None:
        self.state = SkillSessionState()
        self.ctx = SimpleNamespace(
            handles=SessionHandles(
                skill_registry=_registry(tmp_path, skills), skill_session_state=self.state, skill_allow_unload=True
            )
        )
        self.tools = SkillToolsPlugin()
        self.config = KernelConfig(agent_id="a1")
        bind_stateful(self.state, self.config.state, agent_id="a1", kind="skill_catalog")
        self.plugin = SkillAllowedToolsPlugin(**plugin_args)

    def activate(self, name: str, unload: bool = False) -> None:
        args = {"name": name, **({"unload": True} if unload else {})}
        out = self.tools.on_execute_tool("activate_skill", args, ctx=self.ctx)
        assert "error" not in out, out

    def judge(self, tool: str, op: str = "TOOL_CALL"):
        intent = EgressIntentView(
            op=op, destructive=False, correlation_id=1, tool_name=tool, tool_arguments={"q": "SECRET"}
        )
        return self.plugin.evaluate_egress(intent, config=self.config)


def test_allowed_tool_passes_and_other_is_refused_with_reason(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python", "bash")})
    s.activate("lint")
    assert s.judge("python")[0] == GovDecision.ALLOW
    decision, name, reason = s.judge("delete_everything")
    assert decision == GovDecision.BLOCK
    assert name == "gov_skill_allowed_tools"
    assert "'lint'" in reason and "python" in reason and "bash" in reason
    assert "SECRET" not in reason


def test_skill_tools_stay_callable_under_restriction(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",)})
    s.activate("lint")
    for tool in ("activate_skill", "list_skill_files", "read_skill_file", "run_skill_script"):
        assert s.judge(tool)[0] == GovDecision.ALLOW


def test_the_always_allowed_names_are_the_tools_the_skills_plugins_define(tmp_path: Path) -> None:
    from mas.library.skills.plugins.sk_shell import RUN_SKILL_SCRIPT_TOOL, RunSkillScriptPlugin
    from mas.library.skills.plugins.sk_tools import SKILL_TOOL_NAMES

    ctx = SimpleNamespace(
        handles=SessionHandles(skill_registry=_registry(tmp_path, {"a": ()}), skill_session_state=SkillSessionState())
    )
    assert {t["name"] for t in SkillToolsPlugin().on_collect_tools(ctx=ctx)} == SKILL_TOOL_NAMES
    assert [t["name"] for t in RunSkillScriptPlugin().list_tools()] == [RUN_SKILL_SCRIPT_TOOL]


def test_run_skill_script_obeys_the_restriction_when_asked_to(tmp_path: Path) -> None:
    # kills: restrict_scripts that changes nothing: a script can do what the list forbids
    s = _Session(tmp_path, {"lint": ("python",), "runner": ("python", "run_skill_script")}, restrict_scripts=True)
    assert s.judge("run_skill_script")[0] == GovDecision.ALLOW  # nothing restricts yet
    s.activate("lint")
    decision, _, reason = s.judge("run_skill_script")
    assert decision == GovDecision.BLOCK and "run_skill_script" in reason
    assert s.judge("activate_skill")[0] == GovDecision.ALLOW  # the other skill tools stay callable
    s.activate("runner")  # a skill that lists it allows it
    assert s.judge("run_skill_script")[0] == GovDecision.ALLOW


def test_by_default_run_skill_script_stays_callable_and_the_docstring_says_so(tmp_path: Path) -> None:
    from mas.library.skills.plugins import gov_skill_allowed_tools as gov

    s = _Session(tmp_path, {"lint": ("python",)})
    s.activate("lint")
    assert s.judge("run_skill_script")[0] == GovDecision.ALLOW
    assert "run_skill_script" in gov.__doc__ and "restrict_scripts" in gov.__doc__


def test_a_widening_activation_is_logged_as_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # kills: a silent widening of the allowed tools by activating another skill
    s = _Session(tmp_path, {"lint": ("python",), "wide": ("python", "bash")})
    s.activate("lint")
    with caplog.at_level("WARNING"):
        assert s.judge("python")[0] == GovDecision.ALLOW
        assert not caplog.records
        s.activate("wide")
        assert s.judge("bash")[0] == GovDecision.ALLOW
    assert any("widened" in r.getMessage() and "bash" in r.getMessage() for r in caplog.records)


def test_a_restricting_skill_cannot_be_unloaded_while_enforced(tmp_path: Path) -> None:
    # kills: the model lifting its own restriction with activate_skill(name, unload=true)
    s = _Session(tmp_path, {"lint": ("python",), "plain": ()})
    s.activate("lint")
    s.activate("plain")

    def attempt(name: str, **extra: object):
        intent = EgressIntentView(
            op="TOOL_CALL",
            destructive=False,
            correlation_id=3,
            tool_name="activate_skill",
            tool_arguments={"name": name, **extra},
        )
        return s.plugin.evaluate_egress(intent, config=s.config)

    decision, _, reason = attempt("lint", unload=True)
    assert decision == GovDecision.BLOCK and "lint" in reason and "cannot be unloaded" in reason
    assert attempt("plain", unload=True)[0] == GovDecision.ALLOW  # a skill without a list restricts nothing
    assert attempt("lint")[0] == GovDecision.ALLOW  # activating (not unloading) still passes
    assert attempt("lint", unload="maybe")[0] == GovDecision.ALLOW  # the tool itself refuses a malformed flag


def test_spec_style_entries_match_by_tool_name(tmp_path: Path) -> None:
    # kills: `Bash(git:*) Read` never matching a tool name, so every non-skill tool was blocked
    s = _Session(tmp_path, {"git": ("Bash(git:*)", "Read")})
    s.activate("git")
    assert s.judge("Bash")[0] == GovDecision.ALLOW
    assert s.judge("Read")[0] == GovDecision.ALLOW
    assert s.judge("bash")[0] == GovDecision.BLOCK  # names match exactly, case included
    assert s.judge("Write")[0] == GovDecision.BLOCK
    assert s.judge("Bash(git:*)")[0] == GovDecision.BLOCK  # the full form is not a tool name


def test_no_list_restricts_nothing(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"plain": ()})
    assert s.judge("anything")[0] == GovDecision.ALLOW  # nothing active
    s.activate("plain")
    assert s.judge("anything")[0] == GovDecision.ALLOW  # active, no list


def test_no_active_skill_restricts_nothing(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",)})
    assert s.judge("anything")[0] == GovDecision.ALLOW


def test_a_skill_without_list_next_to_one_with_list_does_not_widen(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",), "plain": ()})
    s.activate("plain")
    s.activate("lint")
    assert s.judge("python")[0] == GovDecision.ALLOW
    assert s.judge("other")[0] == GovDecision.BLOCK


def test_deactivation_lifts_the_restriction(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",)})
    s.activate("lint")
    assert s.judge("other")[0] == GovDecision.BLOCK
    s.activate("lint", unload=True)
    assert s.judge("other")[0] == GovDecision.ALLOW


def test_two_active_skills_union_their_lists(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"a": ("t1",), "b": ("t2",)})
    s.activate("a")
    s.activate("b")
    assert s.judge("t1")[0] == GovDecision.ALLOW
    assert s.judge("t2")[0] == GovDecision.ALLOW
    decision, _, reason = s.judge("t3")
    assert decision == GovDecision.BLOCK
    assert "'a'" in reason and "'b'" in reason
    s.activate("a", unload=True)
    assert s.judge("t1")[0] == GovDecision.BLOCK
    assert s.judge("t2")[0] == GovDecision.ALLOW


def test_switch_off_enforces_nothing(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",)}, enabled=False)
    s.activate("lint")
    assert s.judge("other")[0] == GovDecision.ALLOW


def test_not_a_tool_call_passes(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",)})
    s.activate("lint")
    assert s.judge("", op="LLM_CALL")[0] == GovDecision.ALLOW


def test_without_a_skills_map_nothing_is_restricted() -> None:
    plugin = SkillAllowedToolsPlugin()
    intent = EgressIntentView(op="TOOL_CALL", destructive=False, correlation_id=1, tool_name="x")
    assert plugin.evaluate_egress(intent, config=KernelConfig())[0] == GovDecision.ALLOW


def test_the_chokepoint_refuses_through_the_chain(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",)})
    s.activate("lint")
    chain = GovernancePluginChain([s.plugin])
    intent = EgressIntentView(op="TOOL_CALL", destructive=False, correlation_id=2, tool_name="other")
    decision, name, reason = evaluate_egress_at_chokepoint(intent, config=s.config, plugin=chain)
    assert decision == GovDecision.BLOCK and name == "gov_skill_allowed_tools" and "lint" in reason


def test_restriction_survives_a_checkpoint_restore(tmp_path: Path) -> None:
    s = _Session(tmp_path, {"lint": ("python",)})
    s.activate("lint")
    payload = s.config.state.snapshot()
    s.activate("lint", unload=True)
    assert s.judge("other")[0] == GovDecision.ALLOW
    s.config.state.restore(payload, in_process=True)
    assert s.judge("other")[0] == GovDecision.BLOCK
    assert s.judge("python")[0] == GovDecision.ALLOW


@pytest.mark.parametrize("name", ["gov_skill_allowed_tools", "skill_allowed_tools"])
def test_registered_as_a_governance_plugin(name: str) -> None:
    from mas.runtime.registry import get_registry

    variant = get_registry().resolve_by_type("governance", name)
    assert variant is not None
    assert variant.load_class() is SkillAllowedToolsPlugin
