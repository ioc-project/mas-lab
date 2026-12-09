#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Inject skill-access / run-skill-script as system tools.

Default: nothing from the skills system is advertised to the LLM.

Implicit:
  - ``spec.skills`` with at least one entry → ``activate_skill`` (and list/read)
  - at least one of those skills has a ``scripts/`` file → ``run_skill_script``

Explicit (manifest):
  - ``spec.system_plugins: [activate_skill]``
  - ``spec.system_plugins: [run_skill_script]``
  - ``spec.context_sources: [{native: {auto_inject: true}}]`` (scripts)
"""

from __future__ import annotations

from mas.library.skills.plugins.sk_shell import RunSkillScriptPlugin
from mas.library.skills.plugins.sk_tools import SkillToolsPlugin
from mas.runtime.system_plugins import InstanceSystemPlugin, SessionContext


class ActivateSkillPlugin(InstanceSystemPlugin):
    """System plugin wrapping ``SkillToolsPlugin`` (activate/list/read). Granted by ``spec.skills``."""

    name = "activate_skill"

    def make_instance(self, session: SessionContext | None) -> SkillToolsPlugin:
        return SkillToolsPlugin()


class RunSkillScriptSystemPlugin(InstanceSystemPlugin):
    """System plugin wrapping ``RunSkillScriptPlugin``. Granted when a listed skill ships ``scripts/``."""

    name = "run_skill_script"

    def make_instance(self, session: SessionContext | None) -> RunSkillScriptPlugin:
        return RunSkillScriptPlugin(state_dir=session.skills_state_dir if session else None)
