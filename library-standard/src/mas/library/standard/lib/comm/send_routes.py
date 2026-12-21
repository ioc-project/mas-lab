#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A send to an agent that several links reach: the standard route stage under the ``fallback`` layer.

A peer with one link is sent to directly (this module is not involved). A peer whose manifest lists several links at
different priorities has them as the route and its ``alternates`` (``AgentCommRoute``),
ordered by the route table. A send to it goes through the same stack as a model or a tool call: ``RouteStage`` picks the
best link, the ``fallback`` layer moves on to the next when the failure is of a class it moves on from.

A send repeats only when it says so: ``idempotent`` (set when the message has a fixed id, which the receiver drops on a
second delivery). Otherwise it moves to another link only if the request never left (a refused connection, an open
circuit), so a message the first peer may have started working on is never run on a second route (FB-10).
"""

from __future__ import annotations

import contextvars
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mas.library.standard.plugins.layers.fallback import FallbackLayer
from mas.runtime.contracts.engine import ainvoke_call
from mas.runtime.layers.call import CALL, announce, send_call_of
from mas.runtime.layers.route_stage import RouteStage
from mas.runtime.registry.agent_comm_routes import AgentCommRoute
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass, RouteFailed, RoutesExhausted
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

#: The stamps of the last routed send in this context (the route that answered, the table version, the routes that
#: failed before it): what a journal or a trace of the send reads.
LAST_SEND_ROUTE: contextvars.ContextVar[tuple[Mapping[str, str], ...]] = contextvars.ContextVar(
    "mas_send_route", default=()
)

Hop = Callable[[AgentCommRoute], Awaitable[str]]


class NotSent(ClassifiedFailure):
    """The request never left (the link refused the connection): another link may carry the message."""

    sent = False

    def __init__(self, cause: BaseException) -> None:
        super().__init__(str(cause), failure_class=FailureClass.UNAVAILABLE, code="SEND_NOT_SENT")
        self.__cause__ = cause


def _never_left(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, ConnectionRefusedError) or getattr(exc, "sent", True) is False:
            return True
        exc = exc.__cause__
    return False


class _Hop:
    """The leaf of one link: the delivery of the message through it."""

    def __init__(self, link: AgentCommRoute, hop: Hop) -> None:
        self._link, self._hop = link, hop

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        try:
            text = await self._hop(self._link)
        except ClassifiedFailure:
            raise
        except Exception as exc:
            if _never_left(exc):
                raise NotSent(exc) from exc
            raise
        return EngineIoReturn(correlation_id=io.correlation_id, response_kind="TRANSPORT_ACK", text=text)


@dataclass(frozen=True)
class SendFailure(Exception):  # noqa: N818 - the answer of a send that no link carried
    route: str
    cause: BaseException

    def __str__(self) -> str:
        return str(self.cause)


async def asend_routed(
    route: AgentCommRoute,
    hop: Hop,
    *,
    payload: Any,
    correlation_id: int = 0,
    idempotent: bool = False,
    fallback: Mapping[str, Any] | None = None,
) -> str:
    """Deliver through *route* and, when it fails, its alternates. Raises :class:`SendFailure` when no link did.

    ``hop(link)`` delivers through one link and returns the answer; what it raises is that link's failure. A refusal the
    peer answers (a decline) is an outcome, so ``hop`` returns it and no other link is tried."""
    chain = route.chain()
    leaves = {("agent", link.provider): _Hop(link, hop) for link in chain}
    assert route.index is not None, "a route with alternates carries its index"
    index = route.index
    stack = FallbackLayer.wrap(RouteStage(lambda: index, leaves), dict(fallback or {}), call_kinds=("send",))
    io = InvokeEngineIo(correlation_id=max(1, correlation_id), op="TRANSPORT_MSG")
    token = announce(send_call_of(route.agent_id, payload, idempotent=idempotent))
    try:
        ret = await ainvoke_call(stack, io)
    except RoutesExhausted as exc:
        last = exc.failures[-1] if exc.failures else exc
        raise SendFailure(getattr(last, "route", route.provider), getattr(last, "cause", last)) from exc
    except RouteFailed as exc:  # a failure the call could not move on from: the send may have started
        raise SendFailure(exc.route, exc.cause) from exc
    except ClassifiedFailure as exc:  # the fallback layer's refusal: the failure of the one route that ran
        raise SendFailure(route.provider, exc) from exc
    finally:
        CALL.reset(token)
    stamps = [e for e in ret.cache_events if e.get("layer") == "fallback"]
    answered = next(
        (r.provider for r in index.resolve("agent", route.agent_id) if r.provider not in {s["route"] for s in stamps}),
        route.provider,
    )
    LAST_SEND_ROUTE.set(({"layer": "route", "status": "ok", "route": answered, "version": index.version}, *stamps))
    return ret.text
