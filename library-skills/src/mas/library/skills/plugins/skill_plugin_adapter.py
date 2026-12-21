#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""MAS Lab integration adapter for skill plugins.

Adapts SkillPlugin interface to MAS Lab's ContextContract and ToolContract.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from mas.runtime.contracts.context_contract import ContextContract, ContextPart

from .skill_plugin_registry import SkillPluginRegistry

if TYPE_CHECKING:
    from .skill_plugin_base import SkillPlugin

logger = logging.getLogger(__name__)


class SkillPluginContextAdapter(ContextContract):
    """Adapts a SkillPlugin to MAS Lab ContextContract.

    Discovers skills and emits as SYSTEM_SKILLS context.
    """

    def __init__(
        self,
        impl: str = "native",
        base_dir: Path | None = None,
    ):
        self.impl = impl
        self.base_dir = base_dir or Path.cwd()
        self._plugin = None
        self._catalog = None

    def _get_plugin(self) -> SkillPlugin:
        if self._plugin is None:
            registry = SkillPluginRegistry(impl=self.impl)
            self._plugin = registry.get_plugin(base_dir=self.base_dir)
        return self._plugin

    def _build(self, context: dict) -> None:
        """Discover skills on first build."""
        plugin = self._get_plugin()
        self._catalog = plugin.discover(self.base_dir)
        logger.info(f"[{self.impl}] Discovered {len(self._catalog)} skills")

    def collect_context(self) -> list[ContextPart]:
        """Emit Tier 1 metadata as SYSTEM_SKILLS context."""
        if self._catalog is None:
            self._build({})

        # Format catalog for LLM context
        lines = ["## Available Skills (Plugin: {})".format(self.impl)]
        lines.append("")

        for name, meta in sorted(self._catalog.items()):
            lines.append(f"- **{name}**: {meta.description}")
            if meta.compatibility:
                lines.append(f"  - Compatibility: {meta.compatibility}")

        content = "\n".join(lines)

        return [
            ContextPart(
                role="SYSTEM_SKILLS",
                content=content,
                pinned=True,
            )
        ]
