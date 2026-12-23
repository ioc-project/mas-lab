#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract a system plugin implements. No filesystem, no env."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

if TYPE_CHECKING:
    from mas.runtime.contracts.engine_tools import EngineToolContract

ToolResult = Any


class UnknownSystemToolError(KeyError):
    """``call`` received a tool name this plugin does not expose."""


@dataclass(frozen=True)
class ToolDefinition:
    """Advertise entry plus the governance hints ``ToolContract`` already carries."""

    name: str
    description: str = ""
    parameters: Mapping[str, Any] = field(default_factory=dict)
    is_destructive: bool | None = None
    is_idempotent: bool | None = None
    is_read_only: bool | None = None
    is_open_world: bool | None = None
    #: how traces and metrics read a call (``concept``, ``op``, ``subject_arg``); never sent to the model
    semantics: Mapping[str, Any] | None = None

    def as_advertise(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "parameters": dict(self.parameters),
        }
        if self.is_idempotent:
            entry["idempotent"] = True
        if self.is_read_only is not None:
            entry["read_only"] = self.is_read_only
        if self.is_destructive is not None:
            entry["destructive"] = self.is_destructive
        if self.is_open_world is not None:
            entry["open_world"] = self.is_open_world
        if self.semantics:
            entry["semantics"] = dict(self.semantics)
        return entry

    @classmethod
    def from_advertise(cls, spec: Mapping[str, Any]) -> ToolDefinition:
        return cls(
            name=str(spec.get("name") or ""),
            description=str(spec.get("description") or ""),
            parameters=dict(spec.get("parameters") or {}),
            is_destructive=spec.get("destructive"),
            is_idempotent=True if spec.get("idempotent") else None,
            is_read_only=spec.get("read_only"),
            is_open_world=spec.get("open_world"),
            semantics=spec.get("semantics") or None,
        )


@dataclass
class SessionContext:
    """What ``bind`` may read. One of these per session; never stored on a shared instance."""

    spec: Mapping[str, Any] = field(default_factory=dict)
    session_id: str = ""
    agent_id: str = ""
    # the bind this session belongs to: a token the host stamps once per bind so concurrent runs in one process stay
    # apart (empty outside a host)
    bind_scope: str = ""
    hitl_contract: Any = None
    user_io_contract: Any = None
    skills_dir: Path | None = None
    skills_state_dir: Path | None = None


@dataclass
class CallContext:
    """What ``call`` may read. ``ctx`` is the engine turn context when one exists."""

    ctx: Any = None
    user: str = ""
    correlation_id: int = 0
    caller_call_id: str = ""
    #: the APIs of the plugin (``mas.runtime.contracts.apis``): the host sets it on each call; a plugin reads only it
    apis: Any = None


class SystemPluginBase:
    """Defaults for a system plugin. A plugin implements ``tools``, ``bind`` and ``call``.

    A plugin loads only when it is named (``spec.system_plugins`` or the host's request). The plugin class is imported
    only once it is named. ``enabled: false`` turns a named plugin off.
    """

    name: ClassVar[str] = ""
    #: the APIs the plugin uses (``group`` or ``group.api``, see ``mas.runtime.contracts.apis``); none unless declared
    USES: ClassVar[frozenset[str]] = frozenset()

    def tools(self, ctx: Any | None = None) -> Sequence[ToolDefinition]:
        raise NotImplementedError(f"{type(self).__name__} must implement tools")

    def bind(self, session: SessionContext) -> object:
        raise NotImplementedError(f"{type(self).__name__} must implement bind")

    def claims(self, tool: str, *, state: object, ctx: Any | None = None) -> bool:
        """Whether this plugin owns *tool*. A plugin whose tool list depends on the session reads it from *ctx*."""
        return any(definition.name == tool for definition in self.tools(ctx))

    def call(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        state: object,
        context: CallContext,
    ) -> ToolResult:
        raise NotImplementedError(f"{type(self).__name__} must implement call")

    async def acall(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        state: object,
        context: CallContext,
    ) -> ToolResult:
        """Async twin of :meth:`call`. A plugin that does network I/O overrides it."""
        return self.call(tool, args, state=state, context=context)

    def close(self, state: object) -> None:
        return None

    def snapshot(self, state: object) -> Mapping[str, Any]:
        return {}

    def restore(self, snapshot: Mapping[str, Any]) -> object:
        raise NotImplementedError(f"{type(self).__name__} keeps state it cannot restore from a snapshot")


class ToolInstance(Protocol):
    """A tool object: what ``LocalToolProvider`` already calls on application tools."""

    def on_collect_tools(self, *, ctx: Any = None) -> list[dict[str, Any]]: ...

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any: ...


class InstanceSystemPlugin(SystemPluginBase):
    """A system plugin over one :class:`ToolInstance` (N tools, one state).

    ``make_instance(session)`` builds the state; ``None`` asks for an unbound instance that is only
    used to list tools before ``bind``.
    """

    def __init__(self, **_: Any) -> None:
        self._bound: ToolInstance | None = None

    def make_instance(self, session: SessionContext | None) -> ToolInstance:
        raise NotImplementedError(f"{type(self).__name__} must implement make_instance")

    def _instance(self) -> ToolInstance:
        return self._bound if self._bound is not None else self.make_instance(None)

    def tools(self, ctx: Any | None = None) -> Sequence[ToolDefinition]:
        return tuple(ToolDefinition.from_advertise(spec) for spec in self._instance().on_collect_tools(ctx=ctx) or ())

    def bind(self, session: SessionContext) -> object:
        self._bound = self.make_instance(session)
        return self._bound

    def call(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        state: object,
        context: CallContext,
    ) -> ToolResult:
        instance: ToolInstance = state  # type: ignore[assignment]
        names = {str(spec.get("name") or "") for spec in instance.on_collect_tools(ctx=context.ctx) or ()}
        if tool not in names:
            raise UnknownSystemToolError(tool)
        return instance.on_execute_tool(tool, dict(args), ctx=context.ctx, user=context.user)

    def restore(self, snapshot: Mapping[str, Any]) -> object:
        if self._bound is None:
            raise RuntimeError(f"{type(self).__name__}.restore called before bind")
        if snapshot:
            raise NotImplementedError(f"{type(self).__name__} keeps state it cannot restore from a snapshot")
        return self._bound


class SystemPluginHost(Protocol):
    """What the engine asks of the set of system plugins a tool provider bound for an agent."""

    def __iter__(self) -> Iterator[Any]:
        """The bound plugins (each has a ``state`` the engine may offer a host contract to ``adopt``)."""

    def state_for_capability(self, capability: str) -> object | None:
        """The bind state of the granted plugin whose registry row has this capability."""

    def engine_tool_contract(self) -> EngineToolContract:
        """The set as an engine tool contract: it claims the tools its plugins expose and runs them."""
