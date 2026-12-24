#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The memory conformance kit on the SQLite backend, with the hooks the command line cannot give it."""

from __future__ import annotations

from typing import Any

from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
from mas.testkit.contracts.memory import MemoryConformance


def _failing(secret: str) -> Any:
    """A store that cannot be opened: its file would have to live below a regular file."""
    import tempfile
    from pathlib import Path

    # SQLite holds no credential, so there is none to leak; the kit still checks what the failure shows
    blocker = Path(tempfile.mkdtemp()) / "not-a-directory"
    blocker.write_text("x")
    return SemanticMemoryPlugin(db_path=str(blocker / "memory.db"))


def _other_agent(plugin: SemanticMemoryPlugin) -> SemanticMemoryPlugin:
    """A plugin on the same configured store for another agent: the path holds the agent (``{agent_id}``)."""
    other = SemanticMemoryPlugin(db_path=plugin._db_path_template)
    other.agent_id = "agent-two"
    return other


class TestSemanticMemory(MemoryConformance):
    plugin_class = SemanticMemoryPlugin
    failing = staticmethod(_failing)
    other_agent = staticmethod(_other_agent)
