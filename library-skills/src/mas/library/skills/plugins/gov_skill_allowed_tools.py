#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governance plugin that enforces a skill's ``allowed-tools`` list as a restriction while the skill is active.

What the spec says, and what this plugin does
---------------------------------------------
The agentskills.io specification describes ``allowed-tools`` as an experimental list of tools that are
"pre-approved to run": a permission grant, not a restriction. In permissive mode (the default, this plugin not
named) MAS Lab stores the list and treats it as informational. This plugin is the hardened reading: it enforces
the list as a restriction, which is stricter than the spec. ``with-hardened`` (library-standard) lists it as an
optional row, so ``--flavour prod-hardened`` turns it on when this library is installed; it can also be named in
``spec.governance`` on its own.

Rule
----
While at least one *active* skill has a non-empty ``allowed-tools`` list, the model may call only the
tools in the union of those lists, plus the skill tools themselves (``activate_skill``, ``list_skill_files``,
``read_skill_file``: ``SKILL_TOOL_NAMES`` in ``sk_tools``; ``run_skill_script``: ``RUN_SKILL_SCRIPT_TOOL`` in
``sk_shell``). Any other tool call is refused at the
kernel's egress chokepoint, so the rule holds for every tool provider (local, MCP, delegation, engine
tools). A skill with no list restricts nothing and adds nothing; when no active skill has a list, every
call passes. A skill stays active until it is unloaded (``activate_skill(name, unload=true)``, needs
``allow_unload``); a session restore keeps it.

What the rule does not stop
---------------------------
* ``run_skill_script`` stays callable under any restriction (the default): a script runs code of its own, which this
  plugin does not look at, so a skill that lists only ``python`` can still make the model run any script of any
  active or listed skill. ``restrict_scripts: true`` makes it obey the lists like any other tool (it is then allowed
  only when a restricting skill lists ``run_skill_script``); it is off by default so that existing skills keep working.
* ``activate_skill`` of another skill adds that skill's list to the union: the model can widen its own tool set by
  activating a skill with a longer list. The plugin does not refuse it (it would make skills unusable under a
  restriction) and logs a WARNING that names the tools added.
* A skill that restricts cannot be unloaded while this plugin enforces: ``activate_skill(name, unload=true)`` for it
  is refused. Unloading a skill that has no list is allowed.
* Entries match tool names, not arguments: ``Bash(git:*)`` allows every call of the tool ``Bash``, which is wider
  than the pattern says.

The plugin reads the session's skills map (``<agent id>/skills``), which records each activated skill and
its list. Its only state is the last union it saw per agent, kept to notice a widening.

Entries of a list are tool names, matched exactly (case included); the spec's ``Name(arguments)`` form matches the
tool ``Name`` (so ``Bash(git:*) Read`` allows the tools called ``Bash`` and ``Read``, and not ``bash``). A call to
a tool outside the union is refused with a reason that names the skill (or skills) and the allowed tools; the
arguments of the call are never in it.
"""

from __future__ import annotations

import logging

from mas.runtime.boundary.gov.plugin import EgressDecision
from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.state.registry import plugin_map_name

from .sk_shell import RUN_SKILL_SCRIPT_TOOL
from .sk_tools import ACTIVATE_SKILL_TOOL, SKILL_TOOL_NAMES, _unload_flag

logger = logging.getLogger(__name__)

PLUGIN_ID = "gov_skill_allowed_tools"

_SKILLS_PLUGIN_ID = "skills"  # SkillSessionState.plugin_id


def _active_lists(config: KernelConfig) -> dict[str, tuple[str, ...]]:
    """``{skill name: allowed tools}`` for each active skill that has a non-empty list."""
    state = getattr(config, "state", None)
    if state is None:
        return {}
    name = plugin_map_name(_SKILLS_PLUGIN_ID, agent_id=str(getattr(config, "agent_id", "") or ""))
    if not state.has(name):
        return {}
    out: dict[str, tuple[str, ...]] = {}
    for skill, record in state.view(name).activated.items():
        tools = tuple(str(t) for t in (record.allowed_tools or ()))
        if tools:
            out[str(skill)] = tools
    return out


def _entry_name(entry: str) -> str:
    """The tool name of a list entry: ``Bash(git:*)`` is ``Bash``; a plain name is itself."""
    head, paren, _ = entry.strip().partition("(")
    return (head if paren else entry).strip()


def _allowed_names(lists: dict[str, tuple[str, ...]]) -> set[str]:
    return {_entry_name(t) for tools in lists.values() for t in tools}


def refusal_reason(
    tool: str,
    lists: dict[str, tuple[str, ...]],
    always: frozenset[str] = SKILL_TOOL_NAMES | {RUN_SKILL_SCRIPT_TOOL},
) -> str:
    """Text the model sees when *tool* is outside the allowed tools of the active skills."""
    skills = ", ".join(repr(s) for s in lists)
    allowed = sorted({t for tools in lists.values() for t in tools} | always)
    noun = "skill" if len(lists) == 1 else "skills"
    return (
        f"Tool {tool!r} is not allowed while the {noun} {skills} is active: its allowed-tools list is "
        f"{', '.join(allowed)}. Use one of those tools, or unload the skill first."
    )


class SkillAllowedToolsPlugin:
    """Egress BLOCK for a tool outside the ``allowed-tools`` of the active skills; passes everything else."""

    plugin_id = PLUGIN_ID

    def __init__(self, enabled: object = True, restrict_scripts: object = False, **_raw: object) -> None:
        self._enabled = bool(enabled)
        self._restrict_scripts = bool(restrict_scripts)
        self._always = SKILL_TOOL_NAMES | (frozenset() if self._restrict_scripts else {RUN_SKILL_SCRIPT_TOOL})
        self._last_union: dict[str, frozenset[str]] = {}  # agent id -> the union at the last judgement

    def _note_widening(self, config: KernelConfig, lists: dict[str, tuple[str, ...]]) -> None:
        agent = str(getattr(config, "agent_id", "") or "")
        union = frozenset(_allowed_names(lists))
        before = self._last_union.get(agent)
        self._last_union[agent] = union
        if before and union - before:
            logger.warning(
                "an activated skill widened the allowed tools of agent %r: %s added by %s",
                agent,
                sorted(union - before),
                ", ".join(repr(s) for s in lists),
            )

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> EgressDecision:
        if not self._enabled:
            return GovDecision.ALLOW, PLUGIN_ID, "skill allowed-tools enforcement is switched off"
        name = (intent.tool_name or "").strip()
        if intent.op != "TOOL_CALL" or not name:
            return GovDecision.ALLOW, PLUGIN_ID, "not a tool call"
        lists = _active_lists(config)
        if lists:
            self._note_widening(config, lists)
        else:
            self._last_union.pop(str(getattr(config, "agent_id", "") or ""), None)
        if name == ACTIVATE_SKILL_TOOL and lists:
            args = intent.tool_arguments or {}
            try:
                unloading = _unload_flag(args)
            except TypeError:
                unloading = False  # the tool refuses a malformed flag itself
            target = str(args.get("name") or "")
            if unloading and target in lists:
                return (
                    GovDecision.BLOCK,
                    PLUGIN_ID,
                    f"Skill {target!r} restricts the allowed tools and cannot be unloaded while it is enforced.",
                )
        if name in self._always:
            return GovDecision.ALLOW, PLUGIN_ID, "a skill tool is always allowed"
        if not lists:
            return GovDecision.ALLOW, PLUGIN_ID, "no active skill restricts tools"
        if name in _allowed_names(lists):
            return GovDecision.ALLOW, PLUGIN_ID, f"tool {name!r} is in the allowed-tools of an active skill"
        return GovDecision.BLOCK, PLUGIN_ID, refusal_reason(name, lists, self._always)
