#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``models.router.failover``: the ``fallback`` layer over the routes of the served models."""

from __future__ import annotations

from typing import Any

import pytest
from mas.library.standard.lib.llm.model_routing import FailoverProvider, ModelRouting
from mas.runtime.contracts.model_router import RouteCandidate
from mas.runtime.registry.llm_provider_registry import LLMProviderRegistry
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass

_CANDIDATES = [RouteCandidate(model=name, leaf="gw") for name in ("a", "b", "c")]


class _Router:
    def __init__(self, pick: str) -> None:
        self.pick = pick

    def route(self, request: Any, candidates: Any) -> str:
        return self.pick


class _Models:
    """Answers with the model it was sent; a model in ``down`` fails as its class says."""

    kind = "fake"

    def __init__(self, down: dict[str, FailureClass]) -> None:
        self.down = down
        self.tried: list[str] = []

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        model = kwargs["model"]
        self.tried.append(model)
        if model in self.down:
            raise ClassifiedFailure(f"{model} is down", failure_class=self.down[model], code="DOWN")
        return {"role": "assistant", "content": model}


def _provider(inner: _Models, pick: str = "a", failover: Any = True) -> Any:
    registry = LLMProviderRegistry()
    registry.register_provider(inner, models="*")
    routing = ModelRouting(_Router(pick), _CANDIDATES, failover)
    registry.configure(alternates=routing.alternates, order=routing.order)
    return FailoverProvider(registry, max_routes=4) if failover else registry


async def test_without_failover_a_failed_model_fails_the_call() -> None:
    inner = _Models({"a": FailureClass.TRANSIENT})
    with pytest.raises(ClassifiedFailure, match="a is down"):
        await _provider(inner, failover=False).achat_completion(model="a", messages=[])
    assert inner.tried == ["a"]


async def test_failover_goes_on_to_the_next_served_model_and_stamps_the_failed_attempt() -> None:
    inner = _Models({"a": FailureClass.TRANSIENT})
    out = await _provider(inner).achat_completion(model="a", messages=[])
    assert out["content"] == "b" and inner.tried == ["a", "b"]
    assert out["_mas_cache_events"][0]["status"] == "failed" and out["_mas_cache_events"][0]["failure"] == "DOWN"


async def test_failover_follows_the_listed_order_and_never_retries_a_failed_model() -> None:
    inner = _Models({"a": FailureClass.UNAVAILABLE, "c": FailureClass.TRANSIENT})
    out = await _provider(inner, failover=["c", "b"]).achat_completion(model="a", messages=[])
    assert out["content"] == "b" and inner.tried == ["a", "c", "b"]


async def test_failover_stops_when_every_model_failed_and_raises_the_last_failure() -> None:
    inner = _Models({n: FailureClass.TRANSIENT for n in "abc"})
    with pytest.raises(ClassifiedFailure, match="c is down"):
        await _provider(inner).achat_completion(model="a", messages=[])
    assert inner.tried == ["a", "b", "c"]


@pytest.mark.parametrize("kind", [FailureClass.FATAL, FailureClass.APPLICATION])
async def test_a_failure_that_is_not_the_endpoints_is_not_failed_over(kind: FailureClass) -> None:
    inner = _Models({"a": kind})
    with pytest.raises(ClassifiedFailure):
        await _provider(inner).achat_completion(model="a", messages=[])
    assert inner.tried == ["a"]


async def test_a_call_that_succeeds_is_untouched_by_failover() -> None:
    inner = _Models({})
    out = await _provider(inner, pick="b").achat_completion(model="a", messages=[])
    assert out == {"role": "assistant", "content": "b"} and inner.tried == ["b"]


async def test_a_model_that_is_not_served_goes_as_it_is_first_then_to_the_served_ones() -> None:
    inner = _Models({"other": FailureClass.TRANSIENT})
    out = await _provider(inner, pick="other").achat_completion(model="other", messages=[])
    assert out["content"] == "a" and inner.tried == ["other", "a"]
