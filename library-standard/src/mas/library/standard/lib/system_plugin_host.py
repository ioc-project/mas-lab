#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host of the system plugins an agent is granted: construct, bind, route a tool call, snapshot, restore.

:func:`load_system_plugins` resolves the grants (``mas.runtime.system_plugins.grants``), constructs each granted
plugin through the registry and binds it to the session. :class:`BoundSystemPlugins` is the set the agent runs with:
it advertises the tools the plugins expose, routes a call to the plugin that owns the tool (a tool name two plugins
expose is refused at load), and carries every plugin's state through a checkpoint. It is an engine tool contract
(:meth:`BoundSystemPlugins.engine_tool_contract`), so the runtime's engine routes to it without knowing the plugins.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.contracts.tool_provider import ManifestToolLoadError
from mas.runtime.registry import PluginEntry, construct_plugin
from mas.runtime.system_plugins.apis import system_plugin_api
from mas.runtime.system_plugins.contract import (
    CallContext,
    SessionContext,
    SystemPluginBase,
    UnknownSystemToolError,
)
from mas.runtime.system_plugins.grants import grants


@dataclass
class Bound:
    name: str
    urn: str
    plugin: SystemPluginBase
    state: object
    settings: dict[str, Any]
    capability: str = ""
    apis: Any = None


@dataclass
class BoundSystemPlugins:
    """Session-scoped system plugins and the tools they expose."""

    _bound: list[Bound] = field(default_factory=list)
    _by_tool: dict[str, Bound] = field(default_factory=dict)

    def add(self, bound: Bound) -> None:
        names = [definition.name for definition in bound.plugin.tools() if definition.name]
        for name in names:
            other = self._by_tool.get(name)
            if other is not None and other.urn != bound.urn:
                raise ManifestToolLoadError(
                    f"system plugins {other.name!r} and {bound.name!r} both expose tool {name!r}"
                )
        self._bound.append(bound)
        for name in names:
            self._by_tool[name] = bound

    def tool_names(self) -> frozenset[str]:
        return frozenset(self._by_tool)

    def advertise(self, *, ctx: Any = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for bound in self._bound:
            for definition in bound.plugin.tools(ctx=ctx):
                if not definition.name or definition.name in seen:
                    continue
                seen.add(definition.name)
                out.append(definition.as_advertise())
        return out

    def _owner(self, tool_name: str, ctx: Any | None = None) -> Bound | None:
        owner = self._by_tool.get(tool_name)
        if owner is not None:
            return owner
        return next((row for row in self._bound if row.plugin.claims(tool_name, state=row.state, ctx=ctx)), None)

    def claims(self, tool_name: str, ctx: Any | None = None) -> bool:
        return self._owner(tool_name, ctx) is not None

    async def acall(
        self,
        tool: str,
        args: Mapping[str, Any] | None = None,
        *,
        context: CallContext | None = None,
    ) -> Any:
        bound = self._owner(tool, context.ctx if context else None)
        if bound is None:
            raise UnknownSystemToolError(tool)
        context = context or CallContext()
        context.apis = bound.apis
        return await bound.plugin.acall(tool, dict(args or {}), state=bound.state, context=context)

    def snapshot(self) -> dict[str, Any]:
        return {bound.urn: dict(bound.plugin.snapshot(bound.state)) for bound in self._bound}

    def restore(self, snapshot: Mapping[str, Any]) -> None:
        for bound in self._bound:
            blob = snapshot.get(bound.urn)
            if isinstance(blob, Mapping):
                bound.state = bound.plugin.restore(blob)

    def close(self) -> None:
        for bound in self._bound:
            bound.plugin.close(bound.state)

    def state_for_capability(self, capability: str) -> object | None:
        """Bind state of the granted plugin whose registry row has this ``capability``."""
        return next((row.state for row in self._bound if row.capability == capability), None)

    def __iter__(self):
        return iter(self._bound)

    def engine_tool_contract(self) -> SystemPluginDispatcher:
        """This set as an ``EngineToolContract``: the engine routes the tools these plugins expose to it."""
        return SystemPluginDispatcher(self)


def _plugin_class(entry: PluginEntry) -> type[SystemPluginBase]:
    cls = entry.resolve().load_class()
    if not (isinstance(cls, type) and issubclass(cls, SystemPluginBase)):
        raise ManifestToolLoadError(f"{entry.urn!r} is not a system plugin: derive from SystemPluginBase")
    return cls


def _construct(entry: PluginEntry, settings: dict[str, Any]) -> Bound:
    plugin = construct_plugin(_plugin_class(entry), settings)
    return Bound(
        name=entry.urn.rsplit(".", 1)[-1],
        urn=entry.urn,
        plugin=plugin,
        state=None,
        settings=dict(settings),
        capability=str(entry.attributes.get("capability") or ""),
    )


def load_system_plugins(
    spec: Mapping[str, Any] | None = None,
    *,
    host_requested: Iterable[str] = (),
    session: SessionContext | None = None,
) -> BoundSystemPlugins:
    """Resolve, construct and bind the system plugins this agent is granted."""
    spec = dict(spec or {})
    session = session or SessionContext(spec=spec)
    named = grants(spec, host_requested=host_requested)

    to_load: list[tuple[PluginEntry, dict[str, Any]]] = [
        (grant.entry, grant.settings) for grant in named.values() if grant.enabled
    ]
    bound = BoundSystemPlugins()
    for entry, settings in to_load:
        row = _construct(entry, settings)
        row.state = row.plugin.bind(session)
        row.apis = system_plugin_api(row.plugin, {"agent_id": session.agent_id, "session_id": session.session_id})
        bound.add(row)
    return bound


class SystemPluginDispatcher:
    """``EngineToolContract`` over a bound set. Application ToolProviders never see these names."""

    def __init__(self, bound: BoundSystemPlugins) -> None:
        self.bound = bound

    def claims(self, tool_name: str, *, ctx: Any = None) -> bool:
        return self.bound.claims(tool_name, ctx=ctx)

    @staticmethod
    def _context(ctx: Any, user: str, correlation_id: int, caller_call_id: str) -> CallContext:
        return CallContext(
            ctx=ctx,
            user=user or str(getattr(ctx, "user", "") or ""),
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
        )

    async def acall(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        ctx: Any = None,
        correlation_id: int = 0,
        caller_call_id: str = "",
        user: str = "",
        **_: Any,
    ) -> Any:
        return await self.bound.acall(
            tool_name, arguments, context=self._context(ctx, user, correlation_id, caller_call_id)
        )
