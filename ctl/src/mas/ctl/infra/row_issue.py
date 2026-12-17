#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the plugin behind an Application row says is wrong with it: a missing extra, an unusable setting.


An ``agent_comm`` plugin that wants to check a row declares ``attributes: {row_issue: true}`` on its card and has a
classmethod ``row_issue(row) -> str | None`` (one line, with the fix). ctl asks it by the row's ``protocol``; it names
no protocol and imports no library.
"""

from __future__ import annotations

from typing import Any


def row_issue(row: Any) -> str | None:
    """The one-line problem the row's protocol plugin finds in ``row``, or ``None``."""
    if not isinstance(row, dict):
        return None
    protocol = str(row.get("protocol") or "").strip()
    if not protocol:
        return None
    from mas.runtime.registry import get_registry

    registry = get_registry()
    if not any(e.attributes.get("row_issue") for e in registry.entries_named(protocol, "agent_comm")):
        return None
    info = registry.resolve_by_type("agent_comm", protocol)
    return info.load_class().row_issue(row) if info is not None else None


def endpoint_rows(node: Any, path: str = "") -> list[tuple[str, dict[str, Any]]]:
    """``(path, row)`` of every entry of an ``endpoints`` map found anywhere in a document."""
    rows: list[tuple[str, dict[str, Any]]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            if key == "endpoints" and isinstance(value, dict):
                rows.extend((f"{child}.{name}", row) for name, row in value.items() if isinstance(row, dict))
            else:
                rows.extend(endpoint_rows(value, child))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            rows.extend(endpoint_rows(item, f"{path}[{index}]"))
    return rows
