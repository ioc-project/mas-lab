#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""System plugin ``memory``: the model's tools over the memories ``spec.memory`` lists.

Each memory entry names the operations it offers (``tools: {search: memory-search, store: remember, forget: forget}``)
and the tool name for each. The tools are the same for every backend: the plugin routes a call to the named memory
through the ``memory`` contract, so traces read ``concept: memory, op: read|write|delete`` whatever store answers. A
memory whose entry lists no tools is invisible to the model. The plugin is implied by ``spec.memory`` (``mas-ctl
compile`` writes it into ``spec.system_plugins``), the way ``activate_skill`` is implied by ``spec.skills``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from mas.library.standard.lib.memory.entries import MemoryEntry, parse_memory
from mas.library.standard.lib.memory.host import MemoryHost
from mas.runtime.contracts.tool_provider import ManifestToolLoadError
from mas.runtime.system_plugins import (
    CallContext,
    SessionContext,
    SystemPluginBase,
    ToolDefinition,
    UnknownSystemToolError,
)

MAX_QUERY = 2000
MAX_CONTENT = 20000
MAX_KEY = 512


def _schema(properties: Mapping[str, Any], required: Sequence[str]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "properties": dict(properties), "required": list(required)}


def _invalid(schema: Mapping[str, Any], args: Mapping[str, Any]) -> str:
    """What is wrong with ``args`` against the tool's own schema (type, range, length), or ``""``."""
    for name, rule in schema["properties"].items():
        if name not in args or args[name] is None:
            continue
        value = args[name]
        if rule["type"] == "string":
            if not isinstance(value, str):
                return f"{name} must be a string"
            if len(value) > rule.get("maxLength", len(value)):
                return f"{name} is longer than {rule['maxLength']} characters"
        elif isinstance(value, bool) or not isinstance(value, int):
            return f"{name} must be an integer"
        elif not rule.get("minimum", value) <= value <= rule.get("maximum", value):
            return f"{name} must be between {rule['minimum']} and {rule['maximum']}"
    return ""


def _definition(entry: MemoryEntry, op: str, tool: str) -> ToolDefinition:
    if op == "search":
        return ToolDefinition(
            name=tool,
            description=f"Search the {entry.name} memory for facts relevant to a question.",
            parameters=_schema(
                {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_QUERY,
                        "description": "What to look for.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "description": "At most this many matches.",
                    },
                },
                ["query"],
            ),
            is_read_only=True,
            is_idempotent=True,
            semantics={"concept": "memory", "op": "read", "subject_arg": "query"},
        )
    if op == "forget":
        return ToolDefinition(
            name=tool,
            description=f"Forget one fact of the {entry.name} memory, by the key a search returned for it.",
            parameters=_schema(
                {"key": {"type": "string", "minLength": 1, "maxLength": MAX_KEY, "description": "The fact's key."}},
                ["key"],
            ),
            is_read_only=False,
            is_destructive=True,
            is_idempotent=True,
            semantics={"concept": "memory", "op": "delete", "subject_arg": "key"},
        )
    return ToolDefinition(
        name=tool,
        description=f"Remember a fact in the {entry.name} memory.",
        parameters=_schema(
            {
                "content": {"type": "string", "minLength": 1, "maxLength": MAX_CONTENT, "description": "The fact."},
                "source": {"type": "string", "maxLength": 256, "description": "Where the fact comes from."},
            },
            ["content"],
        ),
        is_read_only=False,
        is_destructive=False,
        semantics={"concept": "memory", "op": "write", "subject_arg": ["content"]},
    )


class MemorySystemPlugin(SystemPluginBase):
    """Advertises one tool per operation each memory entry lists, and routes the call to the memory."""

    name = "memory"

    def __init__(self, **_: Any) -> None:
        self._host: MemoryHost | None = None
        self._tools: dict[str, tuple[str, str]] = {}
        self._definitions: tuple[ToolDefinition, ...] = ()

    def bind(self, session: SessionContext) -> object:
        try:
            entries = parse_memory(session.spec, session.agent_id)
        except ValueError as exc:
            raise ManifestToolLoadError(str(exc)) from None
        self._host = MemoryHost(entries)
        self._tools = {tool: (entry.name, op) for entry in entries.values() for op, tool in entry.tools.items()}
        self._definitions = tuple(
            _definition(entry, op, tool) for entry in entries.values() for op, tool in entry.tools.items()
        )
        return self._host

    def tools(self, ctx: Any | None = None) -> Sequence[ToolDefinition]:
        return self._definitions

    def claims(self, tool: str, *, state: object, ctx: Any | None = None) -> bool:
        return tool in self._tools

    def call(self, tool: str, args: Mapping[str, Any], *, state: object, context: CallContext) -> Any:
        target = self._tools.get(tool)
        if target is None:
            raise UnknownSystemToolError(tool)
        host: MemoryHost = state  # type: ignore[assignment]
        name, op = target
        schema = next(d for d in self._definitions if d.name == tool).parameters
        allowed = set(schema["properties"])
        if set(args) - allowed:
            return {"status": "error", "error": f"unknown argument {sorted(set(args) - allowed)[0]!r}"}
        if problem := _invalid(schema, args):
            return {"status": "error", "error": problem}
        if op == "search":
            query = str(args.get("query") or "").strip()
            if not query:
                return {"status": "error", "error": "empty query"}
            read: dict[str, Any] = {"search": query}
            if args.get("limit") is not None:
                read["limit"] = args["limit"]
            answer = host.read(name, read)
            if answer.get("status") == "error":
                return answer
            items = answer.get("items") or []
            return (
                {"query": query, "count": len(items), "items": items}
                if items
                else {
                    "query": query,
                    "count": 0,
                    "items": [],
                    "message": f"no matches for {query!r}",
                }
            )
        if op == "forget":
            key = str(args.get("key") or "")
            if not key.strip():
                return {"status": "error", "error": "empty key"}
            return host.delete(name, key)
        content = str(args.get("content") or "").strip()
        if not content:
            return {"status": "error", "error": "empty content"}
        return host.write(name, {"content": content, "source": str(args.get("source") or "agent")})

    async def acall(self, tool: str, args: Mapping[str, Any], *, state: object, context: CallContext) -> Any:
        # a backend may wait on a network: keep the event loop free
        return await asyncio.to_thread(self.call, tool, args, state=state, context=context)

    def close(self, state: object) -> None:
        if isinstance(state, MemoryHost):
            state.close()

    def snapshot(self, state: object) -> Mapping[str, Any]:
        return {}  # the store holds what is remembered, not the checkpoint

    def restore(self, snapshot: Mapping[str, Any]) -> object:
        if self._host is None:
            raise RuntimeError("MemorySystemPlugin.restore called before bind")
        return self._host
