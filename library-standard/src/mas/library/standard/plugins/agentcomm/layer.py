#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared bind/forward helpers for agent_comm decorator layers."""

from __future__ import annotations

from typing import Any, ClassVar, cast

from mas.library.standard.lib.comm.capabilities import capability_set, read_capabilities
from mas.library.standard.lib.comm.delegation_api import link_uses
from mas.library.standard.lib.comm.send_async import asend_via
from mas.library.standard.lib.comm.send_context import align_send
from mas.runtime.aio import await_on_loop, run_sync, warn_sync_plugin
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, SendContext


class BoundLayer:
    """Forwards unknown methods to the lower layer after ``bind``.

    ``start`` / ``stop`` run at most once and do not forward. The stack
    starts and stops every layer itself, so the link is not started twice.

    Deprecated: write a ``mas.library.standard.lib.stack.Layer`` instead. A
    ``BoundLayer`` still works in ``agent_comm/stack``: ``adapt_legacy`` makes it a layer.
    """

    CAPABILITIES: ClassVar[dict[str, bool]] = capability_set()

    def __init__(self, **_params: Any) -> None:
        self._lower: Any = None
        self._started = False
        self._stopped = False

    def bind(self, lower: object) -> None:
        self._lower = lower

    def _require(self) -> Any:
        if self._lower is None:
            raise AgentCommError(f"{type(self).__name__} is unbound")
        return self._lower

    @property
    def agent_id(self) -> str:
        value = getattr(self._require(), "agent_id", None)
        if not value:
            raise AttributeError("lower layer has no agent_id")
        return str(value)

    @property
    def IN_PROCESS(self) -> bool:  # noqa: N802  (a declared flag: a layer adds no wire, it is the link's)
        return getattr(self._lower, "IN_PROCESS", False) is True

    def capabilities(self) -> dict[str, bool]:
        return read_capabilities(self._require()) or capability_set()

    def uses(self) -> frozenset[str]:
        return link_uses(self._require())

    def start(self) -> None:
        if self._started:
            return
        self._started = True

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True

    async def asend(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        headers: dict[str, str] | None = None,
        context: SendContext | None = None,
    ) -> str:
        if headers is not None or context is not None:
            headers, context = align_send(headers, context)
        if type(self).send is not BoundLayer.send:
            warn_sync_plugin(self, "send", "asend")
            return await run_sync(
                self.send,
                target_agent_id,
                task,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
                context_id=context_id,
                headers=headers,
                context=context,
            )
        return await asend_via(
            self._require(),
            target_agent_id,
            task,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
            headers=headers,
            context=context,
        )

    def send(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        headers: dict[str, str] | None = None,
        context: SendContext | None = None,
    ) -> str:
        """The sync view of :meth:`asend`, for a sync layer that sends down. Never call it from async code."""
        if headers is not None or context is not None:
            headers, context = align_send(headers, context)
        return cast(
            str,
            await_on_loop(
                asend_via(
                    self._require(),
                    target_agent_id,
                    task,
                    correlation_id=correlation_id,
                    caller_call_id=caller_call_id,
                    context_id=context_id,
                    headers=headers,
                    context=context,
                )
            ),
        )

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or self._lower is None:
            raise AttributeError(name)
        return getattr(self._lower, name)
