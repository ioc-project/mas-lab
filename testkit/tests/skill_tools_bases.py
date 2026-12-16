#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A broken skill-tools plugin the report tests and the kit tests both use."""

from __future__ import annotations

from typing import Any


class RaisesOnBadName:
    """Mixin: a tool name the file system cannot take is raised, not answered. Put it before the plugin class."""

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        for value in arguments.values():
            if isinstance(value, str) and ("\x00" in value or len(value) > 255):
                raise ValueError("bad name")
        return super().on_execute_tool(tool_name, arguments, **kwargs)  # type: ignore[misc]
