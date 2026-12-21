#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""System plugins: the syscalls a model may emit."""

from mas.runtime.system_plugins.contract import (
    CallContext,
    InstanceSystemPlugin,
    SessionContext,
    SystemPluginBase,
    ToolDefinition,
    ToolInstance,
    UnknownSystemToolError,
)
from mas.runtime.system_plugins.grants import parse_system_plugin_item, require_entry

__all__ = [
    "CallContext",
    "InstanceSystemPlugin",
    "SessionContext",
    "SystemPluginBase",
    "ToolDefinition",
    "ToolInstance",
    "UnknownSystemToolError",
    "parse_system_plugin_item",
    "require_entry",
]
