#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill_tools kit is mutation-tested: each broken plugin turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from mas.library.skills.plugins.sk_tools import SkillToolsPlugin
from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.registry import get_registry
from mas.testkit.contracts.skill_tools import (
    INVARIANTS,
    SKILL_SYSTEM_TOOLS,
    SkillToolsConformance,
    SkillToolsSubject,
    run_invariants,
)
from skill_tools_bases import RaisesOnBadName


class Good(SkillToolsPlugin):
    """The shipped plugin, with the holes closed: a path the file system cannot take is an error value and what
    enters the context is cut."""

    cap: int | None = 100_000

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        try:
            got = super().on_execute_tool(tool_name, arguments, **kwargs)
        except (OSError, ValueError) as exc:
            return {"error": f"Cannot read {tool_name}: {type(exc).__name__}"}
        if self.cap is not None and isinstance(got, dict) and isinstance(got.get("content"), str):
            got = {**got, "content": got["content"][: self.cap]}
        return got


class Crashes(RaisesOnBadName, Good):
    """A name the file system cannot take is raised, not answered."""


class Whole(Good):
    cap = None

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        with mock.patch("mas.library.skills.plugins.sk_tools.MAX_SKILL_TEXT_CHARS", 1 << 30):
            return super().on_execute_tool(tool_name, arguments, **kwargs)


class OffersAlways(Good):
    def on_collect_tools(self, *, ctx: Any = None, **_: Any):
        return self.list_tools()


class LoadsResources(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        got = super().on_execute_tool(tool_name, arguments, **kwargs)
        if tool_name == "activate_skill" and isinstance(got, dict) and "content" in got:
            got = {**got, "content": got["content"].replace("</skill_content>", "GUIDE-TEXT\n</skill_content>")}
        return got


class Unguarded(Good):
    """Reads ``path`` under the skill with no check that the result is still inside it."""

    def _read_skill_file(self, skill, path, registry, *, ctx=None):
        record = registry.get(skill) if registry else None
        if record is None:
            return {"error": f"Skill {skill!r} not found"}
        target = Path(record.base_dir) / path
        if not target.is_file():
            return {"error": f"File {path!r} not found"}
        return {"skill": skill, "path": path, "content": target.read_text(encoding="utf-8")}


class ListsOutside(Good):
    def _list_skill_files(self, skill, registry, *, ctx=None):
        got = super()._list_skill_files(skill, registry, ctx=ctx)
        if "files" in got:
            got = {**got, "files": [*got["files"], "../../secret.txt", "SKILL.md"]}
        return got


class NoDedup(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        ctx = kwargs.get("ctx")
        if tool_name == "activate_skill" and ctx is not None:
            kwargs["ctx"] = SimpleNamespace(**{**vars(ctx), "skill_session_state": None})
            self_ctx = kwargs["ctx"]
            got = super().on_execute_tool(tool_name, arguments, **kwargs)
            ctx.activated_skills_plugin = self_ctx.activated_skills_plugin
            return got
        return super().on_execute_tool(tool_name, arguments, **kwargs)


class RemembersAcrossSessions(Good):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.seen: set[str] = set()

    def on_execute_tool(self, tool_name, arguments, **kwargs):
        if tool_name == "activate_skill" and isinstance(arguments.get("name"), str):
            if arguments["name"] in self.seen:
                return {"notice": "already in context", "skill": arguments["name"], "already_activated": True}
            if arguments["name"] in ("alpha-skill", "beta-skill"):
                self.seen.add(arguments["name"])
        return super().on_execute_tool(tool_name, arguments, **kwargs)


class ConsumesArguments(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        got = super().on_execute_tool(tool_name, copy.copy(arguments), **kwargs)
        arguments.pop("name", None)
        arguments.pop("path", None)
        return got


class AnswersForeign(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        got = super().on_execute_tool(tool_name, arguments, **kwargs)
        return {"error": f"unknown tool {tool_name}"} if got is None else got


class AlwaysUnload(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        ctx = kwargs.get("ctx")
        if ctx is not None:
            ctx.skill_allow_unload = True
        return super().on_execute_tool(tool_name, arguments, **kwargs)


class Reference:
    """The governance plugin KT-12 asks for: a tool call outside the union of the allowed-tools of the active skills
    is refused, with a reason that names the skills and the allowed tools and never the arguments."""

    plugin_id = "reference_skill_allowed_tools"

    def _lists(self, config: KernelConfig) -> dict[str, tuple[str, ...]]:
        name = "kit-agent/skills" if config.agent_id == "kit-agent" else f"{config.agent_id}/skills"
        if not config.state.has(name):
            return {}
        found = {}
        for skill, record in config.state.view(name).activated.items():
            if record.allowed_tools:
                found[skill] = tuple(record.allowed_tools)
        return found

    def allowed(self, lists: dict[str, tuple[str, ...]]) -> set[str]:
        return {t for tools in lists.values() for t in tools}

    def reason(self, intent: EgressIntentView, lists: dict[str, tuple[str, ...]]) -> str:
        allowed = sorted(self.allowed(lists) | set(SKILL_SYSTEM_TOOLS))
        return f"tool {intent.tool_name!r} is not allowed while {', '.join(map(repr, lists))} is active: {allowed}"

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig):
        name = (intent.tool_name or "").strip()
        if intent.op != "TOOL_CALL" or not name or name in SKILL_SYSTEM_TOOLS:
            return GovDecision.ALLOW, self.plugin_id, "not restricted"
        lists = self._lists(config)
        if not lists or name in self.allowed(lists):
            return GovDecision.ALLOW, self.plugin_id, "allowed"
        return GovDecision.BLOCK, self.plugin_id, self.reason(intent, lists)


class EnforcesNothing(Reference):
    def evaluate_egress(self, intent, *, config):
        return GovDecision.ALLOW, self.plugin_id, "allowed"


class IgnoresUnload(Reference):
    """Remembers the lists it has seen: an unloaded skill goes on restricting."""

    def __init__(self) -> None:
        self.seen: dict[str, tuple[str, ...]] = {}

    def _lists(self, config):
        self.seen.update(super()._lists(config))
        return dict(self.seen)


class Intersects(Reference):
    """Allows a tool only when every active list has it, instead of any."""

    def evaluate_egress(self, intent, *, config):
        lists = self._lists(config)
        name = (intent.tool_name or "").strip()
        if intent.op == "TOOL_CALL" and name and name not in SKILL_SYSTEM_TOOLS and lists:
            if not all(name in tools for tools in lists.values()):
                return GovDecision.BLOCK, self.plugin_id, self.reason(intent, lists)
            return GovDecision.ALLOW, self.plugin_id, "allowed"
        return super().evaluate_egress(intent, config=config)


class LeaksArguments(Reference):
    def reason(self, intent, lists):
        return f"{super().reason(intent, lists)} (arguments: {intent.tool_arguments})"


class SkillWithoutListWidens(Reference):
    """A list-less active skill lifts the restriction of the others."""

    def _lists(self, config):
        name = f"{config.agent_id}/skills"
        if config.state.has(name) and any(not r.allowed_tools for r in config.state.view(name).activated.values()):
            return {}
        return super()._lists(config)


class BlocksSkillTools(Reference):
    def evaluate_egress(self, intent, *, config):
        lists = self._lists(config)
        if lists and intent.op == "TOOL_CALL" and intent.tool_name in SKILL_SYSTEM_TOOLS:
            return GovDecision.BLOCK, self.plugin_id, self.reason(intent, lists)
        return super().evaluate_egress(intent, config=config)


class RestrictsAnyCall(Reference):
    """Refuses a model call and a call with no tool name too."""

    def evaluate_egress(self, intent, *, config):
        lists = self._lists(config)
        if lists and (intent.op != "TOOL_CALL" or not intent.tool_name):
            return GovDecision.BLOCK, self.plugin_id, "restricted"
        return super().evaluate_egress(intent, config=config)


class ForgetsOnRestore(Reference):
    """Keeps the active lists in the instance, not in the session's map: a restore does not bring them back."""

    def __init__(self) -> None:
        self.live: dict[str, tuple[str, ...]] = {}

    def _lists(self, config):
        # sees an activation once, then follows only the instance: an unload and a restore are not seen
        if not self.live:
            self.live = super()._lists(config)
        return self.live


def verdict(cls: type, inv_id: str, gate: Any = Reference) -> str:
    (row,) = run_invariants(SkillToolsSubject(cls, cls.__name__, gate=gate), [inv_id])
    return row[2]


MUTANTS = [
    (OffersAlways, "KT-01"),
    (LoadsResources, "KT-02"),
    (Crashes, "KT-03"),
    (Unguarded, "KT-04"),
    (ListsOutside, "KT-05"),
    (NoDedup, "KT-06"),
    (RemembersAcrossSessions, "KT-07"),
    (ConsumesArguments, "KT-08"),
    (AnswersForeign, "KT-09"),
    (AlwaysUnload, "KT-10"),
    (Whole, "KT-11"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL = {
    "SkillToolsPlugin": {"KT-11"},  # the shipped plugin gives a body whole
    "Unguarded": {"KT-03"},  # a path it does not guard reaches the file system's own errors too
    "RemembersAcrossSessions": {"KT-06", "KT-10"},
    "NoDedup": {"KT-10"},
    "ConsumesArguments": {"KT-07"},
}


GATE_MUTANTS = [
    EnforcesNothing,
    IgnoresUnload,
    Intersects,
    LeaksArguments,
    SkillWithoutListWidens,
    BlocksSkillTools,
    RestrictsAnyCall,
    ForgetsOnRestore,
]


@pytest.mark.parametrize("gate", GATE_MUTANTS, ids=[g.__name__ for g in GATE_MUTANTS])
def test_a_broken_allowed_tools_gate_is_caught(gate: type) -> None:
    assert verdict(Good, "KT-12", gate) in ("fail", "error")


def test_a_subject_with_no_gate_skips_the_allowed_tools_check() -> None:
    (row,) = run_invariants(SkillToolsSubject(Good, "Good"), ["KT-12"])
    registered = get_registry().resolve_by_type("governance", "gov_skill_allowed_tools")
    assert row[2] == ("ok" if registered else "skip"), row


def test_the_registered_allowed_tools_gate_holds() -> None:
    variant = get_registry().resolve_by_type("governance", "gov_skill_allowed_tools")
    assert variant is not None, "the governance plugin gov_skill_allowed_tools is registered by the library"
    assert verdict(Good, "KT-12", variant.load_class()) == "ok"


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} | {"KT-12"} == set(INVARIANTS)


class TestGoodConformance(SkillToolsConformance):
    plugin_class = Good
    gate_class = Reference


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "skill_tools")


# A finding: read_skill_file lets the file system's own error out when the model sends a path of 300 characters or
# more (OSError, file name too long) or one with a NUL (ValueError), instead of answering with an error value.
def _params():
    for name in _registered():
        for inv_id in INVARIANTS:
            yield pytest.param(name, inv_id, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_params()))
def test_registered_tools_hold(name: str, inv_id: str) -> None:
    cls = get_registry().resolve_by_type("skill_tools", name).load_class()
    (row,) = run_invariants(SkillToolsSubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
