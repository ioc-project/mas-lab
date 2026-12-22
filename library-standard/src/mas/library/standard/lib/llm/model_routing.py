#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``models.router`` of an infra, as hooks of the LLM provider registry.

A model router picks, for each call, the served model that gets it. The registry sends a call through a route stage,
so the router is not a stage of its own: ``alternates`` gives the registry the served models as routes that come after
the routes of the model asked, and ``order`` is the router's choice over those routes (the chosen model's first).
``models.router.failover`` is the ``fallback`` layer above the registry: when the route of the chosen model fails with a
transient or unavailable failure, the call goes on to the next route that has not failed, in the order ``failover``
lists (``true``: the order of ``models.served``), until one answers or none is left; then the last failure propagates.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

from mas.runtime.contracts.model_router import ModelRouter, RouteCandidate, RouteRequest, RoutingError
from mas.runtime.contracts.route_table import Route
from mas.runtime.layers.call import CALL, Call, announce, llm_payload
from mas.runtime.layers.lifecycle import Lifecycle
from mas.runtime.registry.llm_model_router import modalities_of
from mas.runtime.reliability.classes import RoutesExhausted
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

logger = logging.getLogger("mas.runtime.registry.llm_model_router")


class ModelRouting:
    """What a model router and its served models give the registry: ``alternates`` and ``order``."""

    def __init__(
        self, router: ModelRouter, candidates: Sequence[RouteCandidate], failover: bool | Sequence[str] = False
    ) -> None:
        self.router = router
        self.candidates = tuple(candidates)
        self.failover = tuple(failover) if isinstance(failover, (list, tuple)) else bool(failover)
        self._by_name = {name: c for c in self.candidates for name in (c.alias, c.model) if name}
        listed = [
            self._by_name[n] for n in (self.failover if isinstance(self.failover, tuple) else ()) if n in self._by_name
        ]
        self._others = tuple({c.model: c for c in (*listed, *self.candidates)}.values())

    def alternates(self, name: str) -> tuple[str, tuple[tuple[str, str], ...]]:
        """The real model *name* stands for, and every other served model with the name its endpoint is called by."""
        known = self._by_name.get(name)
        real = known.model if known else name
        return real, tuple((c.model, c.alias or c.model) for c in self._others if c.model != real)

    async def order(self, io: InvokeEngineIo, routes: Sequence[Route]) -> Sequence[Route]:
        """*routes* with those of the model the router picks first. The router runs on a worker thread."""
        payload = llm_payload() or {}
        asked = str(payload.get("model") or "")
        messages = list(payload.get("messages") or ())
        known = self._by_name.get(asked)
        request = RouteRequest(
            model=known.model if known else asked,
            messages=tuple(messages),
            tools=bool(payload.get("tools")),
            modalities=modalities_of(messages),
        )
        if (
            getattr(type(self.router), "order", ModelRouter.order) is not ModelRouter.order
        ):  # a router that ranks routes itself
            return tuple(await asyncio.to_thread(self.router.order, request, routes, self.candidates))
        chosen = str(await asyncio.to_thread(self.router.route, request, self.candidates) or "")
        picked = self._by_name.get(chosen)
        if picked is None and chosen != request.model:
            offered = ", ".join(sorted({c.model for c in self.candidates}))
            raise RoutingError(f"the router chose {chosen!r}, which is not a served model ({offered})")
        first = picked or known
        if first is None:
            return tuple(routes)
        logger.info("model router sent a call for %r to %r", asked, first.alias or first.model)
        return (*(r for r in routes if r.name == first.model), *(r for r in routes if r.name != first.model))


class _Registry(Lifecycle):
    """The leaf of the failover stack: the call in flight goes to the registry."""

    def __init__(self, registry: Any) -> None:
        self.registry = registry

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        payload = llm_payload()
        if payload is None:
            raise RuntimeError("the registry ran without an LLM call in flight")
        arguments = {k: v for k, v in payload.items() if k != "_result"}
        payload["_result"] = await self.registry.achat_completion(**arguments)
        return EngineIoReturn(correlation_id=io.correlation_id, response_kind="MODEL_TEXT", next_step="STOP", text="")


class FailoverProvider(Lifecycle):
    """A provider registry behind the ``fallback`` layer: ``models.router.failover``, for a caller with no engine
    pipeline of its own (a judge, an embedding). An engine puts the same layer on its infra pipeline."""

    def __init__(self, registry: Any, *, max_routes: int) -> None:
        from mas.runtime.layers.compose import wrap_call_stack

        self.registry = registry
        self._stack = wrap_call_stack(
            _Registry(registry), [{"layer": "fallback", "params": {"max_routes": max_routes}}]
        )

    @property
    def kind(self) -> str:
        return str(self.registry.kind)

    def providers(self) -> list[Any]:
        return self.registry.providers()

    def provider_for(self, model: str) -> Any:
        return self.registry.provider_for(model)

    def stop(self) -> None:
        from mas.runtime.layers.lifecycle import call_stop

        call_stop(self._stack)
        call_stop(self.registry)

    async def achat_completion(self, *, model: str, **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": model, **kwargs}
        token = announce(Call("llm", payload, f"llm:{model}"))
        try:
            ret = await self._stack.ainvoke(InvokeEngineIo(correlation_id=1, op="LLM_CALL"))
        except RoutesExhausted as exhausted:
            raise exhausted.failures[-1].cause from None  # the last failure propagates when no model is left
        finally:
            CALL.reset(token)
        result = payload["_result"]
        if ret.cache_events:
            result = {**result, "_mas_cache_events": list(ret.cache_events)}  # the models that failed, for the record
        return result
