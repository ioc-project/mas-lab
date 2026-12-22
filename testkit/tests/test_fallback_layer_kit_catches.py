#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The fallback invariants (FB-*) of the call layer kit are mutation-tested: each broken fallback layer turns its
named invariant red; the real one passes every invariant."""

from __future__ import annotations

import pytest
from kit_rows import OUTSIDE, one_row
from mas.library.standard.plugins.layers.fallback import FallbackLayer
from mas.runtime.layers.call import CALL, announce, skipped_routes, with_meta
from mas.runtime.reliability.classes import NoRoute, RouteFailed
from mas.testkit.contracts.call_layer import INVARIANTS, CallLayerConformance, CallLayerSubject, run_invariants

FB = [i for i in INVARIANTS if i.startswith("FB-")]


def verdict(cls: type, inv_id: str) -> str:
    return one_row(run_invariants(CallLayerSubject(cls, cls.__name__), only=[inv_id]))[2]


class TestFallbackConformance(CallLayerConformance):
    plugin_class = FallbackLayer


def test_the_real_layer_holds_every_fallback_invariant() -> None:
    assert {i: verdict(FallbackLayer, i) for i in FB} == dict.fromkeys(FB, "ok")


class _Mutant(FallbackLayer):
    @classmethod
    def wrap(cls, inner, params=None, *, call_kinds=None):  # noqa: ANN001, ANN206
        layer = super().wrap(inner, params, call_kinds=call_kinds)
        layer.__class__ = cls
        return layer


class SkipsNothing(_Mutant):
    """Asks the stage again without saying which route failed: it gets the same route."""

    async def ainvoke(self, io):  # noqa: ANN001, ANN201
        last = None
        for _ in range(3):
            try:
                return await self.inner.ainvoke(io)
            except RouteFailed as failed:
                last = failed
        raise last


class MovesOnFromAnything(_Mutant):
    on = tuple(__import__("mas.runtime.reliability.classes", fromlist=["FailureClass"]).FailureClass)


class StampsOnSuccess(_Mutant):
    async def ainvoke(self, io):  # noqa: ANN001, ANN201
        ret = await super().ainvoke(io)
        return ret.model_copy(update={"cache_events": [{"layer": "fallback"}]})


class SwallowsTheStamps(_Mutant):
    async def ainvoke(self, io):  # noqa: ANN001, ANN201
        ret = await super().ainvoke(io)
        return ret.model_copy(update={"cache_events": []})


class RaisesTheLastFailure(_Mutant):
    async def ainvoke(self, io):  # noqa: ANN001, ANN201
        from mas.runtime.reliability.classes import RoutesExhausted

        try:
            return await super().ainvoke(io)
        except RoutesExhausted as exhausted:
            raise exhausted.failures[-1] from None


class WaitsBetweenRoutes(_Mutant):
    async def ainvoke(self, io):  # noqa: ANN001, ANN201
        import asyncio

        token = announce(with_meta(CALL.get() or __import__("mas.runtime.layers.call", fromlist=["Call"]).Call("llm")))
        try:
            await asyncio.sleep(0.6)
        finally:
            CALL.reset(token)
        return await super().ainvoke(io)


class IgnoresMaxRoutes(_Mutant):
    @classmethod
    def wrap(cls, inner, params=None, *, call_kinds=None):  # noqa: ANN001, ANN206
        return super().wrap(inner, {k: v for k, v in (params or {}).items() if k != "max_routes"} | {"max_routes": 50})


class IgnoresDeadline(_Mutant):
    @classmethod
    def wrap(cls, inner, params=None, *, call_kinds=None):  # noqa: ANN001, ANN206
        return super().wrap(inner, {k: v for k, v in (params or {}).items() if k != "deadline_s"})


class WrapsNoRoute(_Mutant):
    async def ainvoke(self, io):  # noqa: ANN001, ANN201
        from mas.runtime.reliability.classes import RoutesExhausted

        try:
            return await super().ainvoke(io)
        except NoRoute as none:
            raise RoutesExhausted("kit", ()) from none


class IgnoresSent(_Mutant):
    """Moves a call that must not repeat on, whatever the request did."""

    def _eligible(self, failure, idempotent):  # noqa: ANN001, ANN201
        return failure.failure_class in self.on


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (SkipsNothing, "FB-01"),
        (MovesOnFromAnything, "FB-02"),
        (StampsOnSuccess, "FB-03"),
        (SwallowsTheStamps, "FB-04"),
        (RaisesTheLastFailure, "FB-05"),
        (WaitsBetweenRoutes, "FB-06"),
        (IgnoresMaxRoutes, "FB-07"),
        (IgnoresDeadline, "FB-08"),
        (WrapsNoRoute, "FB-09"),
        (IgnoresSent, "FB-10"),
    ],
)
def test_a_broken_fallback_layer_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert verdict(mutant, inv_id) in ("fail", "error")


def test_every_fallback_invariant_has_a_mutant() -> None:
    assert set(FB) == {f"FB-{i:02d}" for i in range(1, 11)}


def test_a_layer_that_does_not_fall_back_is_outside_these_invariants() -> None:
    from mas.library.standard.plugins.layers.retry import RetryLayer

    assert {verdict(RetryLayer, i) for i in FB} == {OUTSIDE}


def test_the_skip_set_is_what_the_stage_reads() -> None:
    token = announce(
        with_meta(__import__("mas.runtime.layers.call", fromlist=["Call"]).Call("llm"), skip=frozenset({"a"}))
    )
    try:
        assert skipped_routes() == {"a"}
    finally:
        CALL.reset(token)
