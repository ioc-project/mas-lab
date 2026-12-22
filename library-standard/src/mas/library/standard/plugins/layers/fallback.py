#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Fallback layer: a call whose route failed goes to the next route of its name.

One shared layer (``per: all``) above the route stage. It holds no table: it sends the call down, and when the stage
raises :class:`RouteFailed` it asks the table ``reliability/fallback.machine.yaml`` what to do, then sends the call down
again with the failed route added to ``meta["skip"]`` so the stage picks the next one. It never waits and never retries
inside a route; that is the retry layer's work, below, and it has run before a failure gets here.

A call moves on only when the failure is of a class in ``on`` and going on cannot run the call twice: the call may
repeat (a model call, a tool the spec declares idempotent, a send that says so), or its request never left (a refused
connection, an open circuit). Anything else ends the call as the failure it was, untouched. A call that ran out of
routes (``max_routes`` tried, none left, or ``deadline_s`` spent across all of them) raises :class:`RoutesExhausted`
with every route's failure. A success passes through as it came; one that went through a failed route carries a stamp
per failed route in ``cache_events``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from mas.library.standard.lib.stack.call import LayerLifecycle
from mas.runtime.contracts.engine import ainvoke_call, apreview_call
from mas.runtime.driver.executors import clock
from mas.runtime.layers.call import CALL, Call, announce, with_meta
from mas.runtime.layers.call_kinds import call_kind_matches, op_kind
from mas.runtime.layers.target import call_is_idempotent
from mas.runtime.reliability.classes import FailureClass, NoRoute, RouteFailed, RoutesExhausted
from mas.runtime.reliability.log import LOGGER, extra
from mas.runtime.reliability.tables import Run
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

DEFAULT_MAX_ROUTES = 3

PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "max_routes": {"type": "integer", "minimum": 1, "default": DEFAULT_MAX_ROUTES},
        "on": {
            "type": "array",
            "items": {"enum": [c.value for c in FailureClass]},
            "uniqueItems": True,
            "description": "The failure classes a call moves on from. Default transient and unavailable.",
        },
        "deadline_s": {
            "type": "number",
            "exclusiveMinimum": 0,
            "description": "One deadline for the call across every route (the timeout layer bounds each route).",
        },
    },
    "examples": [{}, {"max_routes": 2, "on": ["unavailable"], "deadline_s": 30}],
}


@dataclass
class FallbackLayer(LayerLifecycle):
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = PARAMS_SCHEMA
    per = "all"
    call_kinds = ("llm", "tool", "send")
    priority = 90
    # It reads the failures the route stage raises, below it; the engine above is not what it waits on.
    observes_failures = False
    refuses = False
    keeps_state = False
    falls_back = True

    inner: Any = None
    max_routes: int = DEFAULT_MAX_ROUTES
    on: tuple[FailureClass, ...] = (FailureClass.TRANSIENT, FailureClass.UNAVAILABLE)
    deadline_s: float | None = None
    middleware_id: str = "fallback"

    @classmethod
    def wrap(
        cls,
        inner: Any,
        params: dict[str, Any] | None = None,
        *,
        call_kinds: tuple[str, ...] | None = None,
    ) -> "FallbackLayer":
        raw = dict(params or {})
        wrapped = cls(
            inner=inner,
            max_routes=int(raw.get("max_routes", DEFAULT_MAX_ROUTES)),
            on=tuple(FailureClass(c) for c in raw["on"]) if raw.get("on") else cls.on,
            deadline_s=float(raw["deadline_s"]) if raw.get("deadline_s") else None,
        )
        if call_kinds is not None:
            wrapped.call_kinds = call_kinds
        return wrapped

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        head = await apreview_call(self.inner, op, correlation_id=correlation_id)
        label = f"[fallback max_routes={self.max_routes}]"
        return f"{label}\n{head}".strip() if head else label

    def _eligible(self, failure: RouteFailed, idempotent: bool) -> bool:
        """The failure is of a class to move on from, and moving on cannot run a call that must not repeat twice."""
        return failure.failure_class in self.on and (idempotent or not failure.sent)

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        if not call_kind_matches(io.op, self.call_kinds):
            return await ainvoke_call(self.inner, io)
        base = CALL.get() or Call(op_kind(io.op))
        idempotent = call_is_idempotent(self.inner, io)
        deadline = base.meta.get("deadline_s", self.deadline_s)
        end = clock.monotonic() + float(deadline) if deadline else None
        run = Run("fallback", routes=max(1, self.max_routes))
        run.fire("start")
        failures: list[RouteFailed] = []
        while True:
            meta: dict[str, Any] = {"skip": frozenset(f.route for f in failures)}
            if end is not None:
                meta["deadline_s"] = max(end - clock.monotonic(), 1e-3)
            token = announce(with_meta(base, **meta))
            try:
                ret = await ainvoke_call(self.inner, io)
            except RouteFailed as failed:
                event = "eligible_fail" if self._eligible(failed, idempotent) else "final_fail"
                failures.append(failed)
                out = run.fire(event)
                if out == "try" and end is not None and clock.monotonic() >= end:
                    out = run.fire("none_left")
                if out == "try":
                    self._log(failed, base)
                    continue
                if out == "refused":
                    raise failed.cause from None
                raise RoutesExhausted(base.target or io.op, tuple(failures)) from failed
            except NoRoute as none_left:
                if run.fire("none_left") == "refused":
                    raise
                raise RoutesExhausted(base.target or io.op, tuple(failures)) from none_left
            finally:
                CALL.reset(token)
            run.fire("ok")
            if not failures:
                return ret
            stamps = [{"layer": "fallback", "status": "failed", "route": f.route, "failure": f.code} for f in failures]
            return ret.model_copy(update={"cache_events": [*ret.cache_events, *stamps]})

    @staticmethod
    def _log(failed: RouteFailed, call: Call) -> None:
        LOGGER.warning(
            "route %s of %s failed (%s); the call goes on to the next route",
            failed.route,
            call.target,
            failed.code,
            extra=extra(target=call.target, failure_class=failed.failure_class.value, outcome="route_failed"),
        )
