#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The route stage: the leaf of a shared call stack that turns a name into a provider.

A call announces what it is for (``llm:<model>``, ``tool:<name>``, ``peer:<id>``). The stage reads that, asks the route
table for the routes of the name, skips the ones the call has already tried (``meta["skip"]``, set by the fallback
layer), and sends the call down the stack of the first one left. Whatever leaves that stack as a typed failure is
wrapped in :class:`RouteFailed` with the route id and whether the request went out, so a layer above can decide whether
another route may run the call again. The call goes out under ``requesting_typed()``: a provider that answers plain
errors by default (a tool or peer link) then raises typed ones that say whether the request left, so no route
needs ``typed_errors`` set by hand. A return passes through: an error a provider answers is an outcome, not a route
that failed. A name with no route left raises :class:`NoRoute`.

The stage holds no table. It reads the current index once per call from ``index()``, so a refresh that swaps the index
changes the routes of the next call and never of one in flight. Without a ``fallback`` layer above it, a call goes to
the best route and a failure of it is the failure of the call.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from mas.runtime.contracts.engine import ainvoke_call
from mas.runtime.contracts.route_table import Route, RouteIndex
from mas.runtime.layers.call import CALL, skipped_routes
from mas.runtime.layers.target import classifier_for
from mas.runtime.reliability.classes import ClassifiedFailure, NoRoute, RouteFailed
from mas.runtime.reliability.provider_caps import requesting_typed
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

_KINDS = {"llm": "llm", "tool": "tool", "peer": "agent"}


def route_key(target: str) -> tuple[str, str] | None:
    """``(route kind, name)`` of a call target (``llm:gpt``, ``tool:grep``, ``peer:ops``), or ``None``."""
    prefix, _, name = target.partition(":")
    kind = _KINDS.get(prefix)
    return (kind, name) if kind and name else None


class RouteStage:
    """Send each call to the best route of its name that it has not tried.

    ``leaves`` maps ``(kind, provider id)`` to the stack of that route (anything with ``ainvoke``). ``order`` may rank
    the routes of a call (``ModelRouter.order``); it gets the routes and returns them in the order to try, or an
    awaitable of it (an order that blocks runs on a worker thread)."""

    def __init__(
        self,
        index: Callable[[], RouteIndex],
        leaves: Mapping[tuple[str, str], Any],
        *,
        order: Callable[[InvokeEngineIo, Sequence[Route]], Sequence[Route] | Awaitable[Sequence[Route]]] | None = None,
    ) -> None:
        self._index, self._leaves, self._order = index, leaves, order

    async def next_route(self, io: InvokeEngineIo) -> Route:
        """The route this call goes to now. Raises :class:`NoRoute` when it has none left."""
        call = CALL.get()
        key = route_key(call.target) if call is not None else None
        if key is None:
            raise NoRoute(call.target if call is not None else io.op)
        skip = skipped_routes()
        routes = tuple(r for r in self._index().resolve(*key) if r.id not in skip)
        if routes and self._order is not None:
            ordered = self._order(io, routes)
            routes = tuple(await ordered if inspect.isawaitable(ordered) else ordered)
        if not routes:
            raise NoRoute(key[1])
        return routes[0]

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        route = await self.next_route(io)
        try:
            with requesting_typed():
                return await ainvoke_call(self._leaves[(route.kind, route.provider)], io)
        except RouteFailed:
            raise
        except ClassifiedFailure as exc:
            raise RouteFailed(route.id, exc) from exc
        except Exception as exc:  # noqa: BLE001 - classified: what is not typed becomes a typed failure of this route
            raise RouteFailed(route.id, classifier_for(io)(exc)) from exc
