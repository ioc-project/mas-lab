#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The system plugins a spec asks for without naming them, written into the spec.

The runtime loads a system plugin only when the spec names it. ``fill_system_plugins`` is the one place that names the
plugins a spec implies: ``inbox`` for a receive API that queues messages, ``activate_skill`` for a spec that lists
skills, ``run_skill_script`` for a skill that ships scripts, ``memory`` for a memory that offers tools.
``fill_agent_defaults`` calls it, so a compiled spec (which ``mas-ctl compile`` shows and every run builds from) is
the list of plugins a run instantiates. A name the spec already gives (in ``system_plugins``, including ``enabled:
false``, or as a deprecated ``{kind: system}`` tool entry) is left alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any


def default_system_plugins(
    spec: Mapping[str, Any],
    *,
    skills_dir: Path | str | None = None,
    auto_inject_scripts: bool = False,
) -> list[str]:
    names: list[str] = []
    from mas.library.standard.plugins.system_tools.receive_rules import queues_messages

    if queues_messages(spec):
        names.append("inbox")
    memory = spec.get("memory")
    if isinstance(memory, Mapping) and any(isinstance(e, Mapping) and e.get("tools") for e in memory.values()):
        names.append("memory")
    from mas.library.skills.plugins.skill_rules import should_inject_activate_skill, should_inject_run_skill_script

    skills, tools = spec.get("skills"), spec.get("tools")
    if should_inject_activate_skill(skills_spec=skills, tools_spec=tools):
        names.append("activate_skill")
    base_dir = Path(skills_dir) if skills_dir else Path(".")
    if should_inject_run_skill_script(
        skills_spec=skills, tools_spec=tools, base_dir=base_dir, auto_inject_scripts=auto_inject_scripts
    ):
        names.append("run_skill_script")
    return names


def _named(spec: Mapping[str, Any]) -> set[str]:
    from mas.runtime.system_plugins.grants import parse_system_plugin_item

    names = {parse_system_plugin_item(item)[0] for item in spec.get("system_plugins") or []}
    for item in spec.get("tools") or []:
        if isinstance(item, Mapping) and item.get("kind") == "system" and item.get("name"):
            names.add(str(item["name"]))
    return names


def fill_system_plugins(
    doc: dict[str, Any],
    *,
    skills_dir: Path | str | None = None,
    auto_inject_scripts: bool = False,
) -> list[str]:
    """Append the implied plugin names to ``spec.system_plugins`` in place; return the names added."""
    spec = doc.setdefault("spec", {})
    taken = _named(spec)
    added = [
        name
        for name in default_system_plugins(spec, skills_dir=skills_dir, auto_inject_scripts=auto_inject_scripts)
        if name not in taken
    ]
    if added:
        spec["system_plugins"] = [*(spec.get("system_plugins") or []), *added]
    return added
