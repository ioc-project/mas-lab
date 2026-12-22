#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contracts for engine tools that cross into ctl orchestration."""

from __future__ import annotations

from typing import Any, Protocol


class EngineToolBudgetExceeded(RuntimeError):
    """A governed orchestration action was refused by the facade."""


class EngineToolContext(Protocol):
    """What an engine-tool plugin receives instead of the raw materialized run.

    Sized to the three operations `LlmDelegator.delegate()` and
    `SubagentSpawner.spawn()` actually perform. A plugin holding this cannot
    enumerate other agents, reach the comm bus, or skip the spawn ledger,
    because enforcement lives in the implementation of these methods rather
    than in plugin discipline.
    """

    async def arun_turn(
        self,
        agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
    ) -> str:
        """Async twin of :meth:`run_turn`."""
        ...

    def spawn_instance(self, manifest: dict[str, Any], *, template_id: str) -> str:
        """Materialize a new child agent and return its minted id.

        Raises ``EngineToolBudgetExceeded`` rather than silently no-opping
        when the spawn ledger refuses.
        """
        ...

    def teardown_instance(self, agent_id: str) -> None:
        """Remove a child agent and release everything scoped to it."""
        ...

    @property
    def depth(self) -> int: ...

    @property
    def session_id(self) -> str: ...

    @property
    def parent_agent_id(self) -> str: ...


class EngineToolContract(Protocol):
    """Claim and execute one orchestration-level tool call."""

    def claims(self, tool_name: str, *, ctx: Any = None) -> bool: ...

    async def acall(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        ctx: Any = None,
        correlation_id: int = 0,
        caller_call_id: str = "",
    ) -> str: ...


class SubagentContract(Protocol):
    """Spawn a bounded, named subagent template for one task."""

    def is_subagent_tool(self, tool_name: str) -> bool: ...

    async def aspawn(
        self,
        template_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
    ) -> str: ...


class ApiEngineToolContext:
    """The context an engine tool is handed: its three orchestration calls are the ``children`` APIs of the plugin.

    ``spawn_instance``, ``arun_turn`` and ``teardown_instance`` are the host's bound functions when the plugin declared
    ``children.spawn``, ``children.run`` and ``children.stop``, and refusers (``ApiNotDeclared``, one ``api_refused``
    event) when it did not. Nothing else of the run is reachable through it: the plugin reads the ids, the depth and
    the observability of its parent, and no more."""

    def __init__(self, api: Any, inner: Any) -> None:
        self.spawn_instance = api.children.spawn
        self.arun_turn = api.children.run
        self.teardown_instance = api.children.stop
        self.api = api
        self._inner = inner

    @property
    def depth(self) -> int:
        return self._inner.depth

    @property
    def session_id(self) -> str:
        return self._inner.session_id

    @property
    def parent_agent_id(self) -> str:
        return self._inner.parent_agent_id

    def observability_of(self, agent_id: str) -> Any:
        """The observability of an agent of the run (where a plugin records what it did), or ``None``."""
        read = getattr(self._inner, "observability_of", None)
        return read(agent_id) if callable(read) else None


def children_doors(context: Any) -> dict[str, Any]:
    """The host's functions behind the ``children`` APIs, over a context."""
    return {
        "children.spawn": context.spawn_instance,
        "children.run": context.arun_turn,
        "children.stop": context.teardown_instance,
    }


def children_state(context: Any) -> Any:
    """What the ``children`` APIs move: the spawn count of the session and the children alive. A snapshot to compare."""
    ledger = getattr(context, "ledger", None)
    count = getattr(ledger, "spawn_count", None)
    session = getattr(context, "session_id", "")
    return (count(session) if callable(count) else None, tuple(sorted(getattr(context, "_children", None) or ())))


def gated_engine_tool_context(plugin_cls: type, context: Any, *, name: str = "") -> ApiEngineToolContext:
    """``context`` for a plugin of class ``plugin_cls``: wired once from what the class declares (``children``)."""
    from mas.runtime.contracts.apis import build_api, declared_uses

    ids = {"agent_id": getattr(context, "parent_agent_id", ""), "session_id": getattr(context, "session_id", "")}
    api = build_api(
        "engine_tool_provider",
        name or plugin_cls.__name__,
        declared_uses(plugin_cls, "engine_tool_provider"),
        children_doors(context),
        context=ids,
        probe=lambda: children_state(context),
    )
    return ApiEngineToolContext(api, context)
