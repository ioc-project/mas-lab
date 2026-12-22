#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Bidirectional infra middleware chain: forward queries, backward replies."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

MiddlewareHandler = Callable[["InfraChainContext"], Optional[dict[str, Any]]]


@dataclass
class InfraChainContext:
    """The operation an infra pipeline handles: its query, its number and the entry now running."""

    query: dict[str, Any]
    correlation_id: int = 0  # the number of the operation (``InvokeEngineIo.correlation_id``) the chain handles
    target: str = "LLM_CALL"
    entry_id: Optional[str] = None


@dataclass
class BidirectionalInfraPipeline:
    """Serial forward query chain, then backward reply chain.

    Each middleware handler receives :class:`InfraChainContext` and returns:

    * ``None`` — passthrough (default)
    * ``dict`` — short-circuit with a reply (forward) or transformed reply (backward)
    """

    forward_handlers: list[tuple[str, MiddlewareHandler]]
    reply_handlers: list[tuple[str, MiddlewareHandler]] = field(default_factory=list)

    def forward_query(self, ctx: InfraChainContext) -> tuple[Optional[dict[str, Any]], bool]:
        """Walk forward; return ``(reply, handled)`` when a handler short-circuits."""
        for entry_id, handler in self.forward_handlers:
            ctx.entry_id = entry_id
            reply = handler(ctx)
            if reply is not None:
                return reply, True
        return None, False

    def backward_reply(self, ctx: InfraChainContext, reply: dict[str, Any]) -> dict[str, Any]:
        """Walk backward through reply handlers (cache, logging, …)."""
        current = reply
        handlers = self.reply_handlers or list(reversed(self.forward_handlers))
        for entry_id, handler in handlers:
            ctx.entry_id = entry_id
            ctx.query = dict(current)
            transformed = handler(ctx)
            if transformed is not None:
                current = transformed
        return current

    @classmethod
    def from_pipeline_steps(
        cls,
        steps: list[dict[str, Any]],
        *,
        handlers: Optional[dict[str, MiddlewareHandler]] = None,
    ) -> "BidirectionalInfraPipeline":
        """Build from resolved infra pipeline dicts (middleware name → handler)."""
        registry = handlers or {}
        forward: list[tuple[str, MiddlewareHandler]] = []
        for step in steps:
            name = str(step.get("layer") or step.get("ref") or "layer")
            forward.append((name, registry.get(name, _passthrough)))
        return cls(forward_handlers=forward)


def _passthrough(_ctx: InfraChainContext) -> None:
    return None
