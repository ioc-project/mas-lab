#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""In-process agent_comm links for the shared checks. Not product plugins."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, ClassVar

from mas.library.standard.lib.comm.capabilities import capability_set
from mas.library.standard.lib.comm.delegation_api import LINK_USES
from mas.library.standard.lib.comm.headers import bound_headers, merge_headers
from mas.library.standard.lib.comm.send_context import align_send
from mas.library.standard.plugins.agentcomm.layer import BoundLayer
from mas.runtime.aio import settle
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, SendContext


class MockUnicastLink(BoundLayer):
    """Decorator/test layer that advertises unicast and not group."""

    CAPABILITIES: ClassVar[dict[str, bool]] = capability_set(unicast=True)
    USES: ClassVar[frozenset[str]] = LINK_USES

    def __init__(self, agent_id: str = "", **params: Any) -> None:
        super().__init__(**params)
        self._label = agent_id

    def capabilities(self) -> dict[str, bool]:
        return dict(self.CAPABILITIES)


class MockLink:
    """In-process unicast mesh for the shared checks. Not a product plugin."""

    CAPABILITIES: ClassVar[dict[str, bool]] = capability_set(unicast=True)
    USES: ClassVar[frozenset[str]] = LINK_USES

    def __init__(self, agent_id: str, peers: dict[str, MockLink] | None = None) -> None:
        self.agent_id = agent_id
        self._peers = peers if peers is not None else {}
        self._on_request: Callable[..., str] | None = None
        self._starts = 0
        self._stops = 0

    def capabilities(self) -> dict[str, bool]:
        return dict(self.CAPABILITIES)

    def start(self) -> None:
        self._starts += 1

    def stop(self) -> None:
        self._stops += 1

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
        del correlation_id, caller_call_id, context_id
        peer = self._peers.get(target_agent_id)
        if peer is None:
            raise AgentCommError(f"missing peer {target_agent_id!r}")
        headers, _context = align_send(headers, context, sender=self.agent_id)
        merged = merge_headers(headers)
        handler = peer._on_request
        with bound_headers(merged):
            if handler is None:
                return f"ack:{task}"
            return await settle(handler(task))


def make_mock_mesh(names: Sequence[str] = ("a", "b", "c")) -> list[MockLink]:
    peers: dict[str, MockLink] = {}
    links = [MockLink(name, peers) for name in names]
    for link in links:
        peers[link.agent_id] = link
    return links
