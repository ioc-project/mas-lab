#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The LLM provider registry is a route stage over its providers: claims build the route table, a call goes to the best
route of its model, a table that is rebuilt is swapped in whole, and a failure is the provider's own."""

from __future__ import annotations

from typing import Any

import pytest
from mas.runtime.contracts.route_table import Route
from mas.runtime.layers.lifecycle import Lifecycle
from mas.runtime.registry.llm_provider_registry import LLMProviderRegistry, via
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass


class _Endpoint:
    kind = "fake"

    def __init__(self, name: str, *, fail: Exception | None = None) -> None:
        self.name, self.fail, self.calls = name, fail, []

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.fail is not None:
            raise self.fail
        return {"role": "assistant", "content": self.name, "model": kwargs["model"]}


def _registry(claims: dict[str, Any]) -> tuple[LLMProviderRegistry, _Endpoint, _Endpoint]:
    """``a`` claims what ``claims["a"]`` says (it changes), ``b`` is the catch-all."""
    a, b = _Endpoint("a"), _Endpoint("b")
    registry = LLMProviderRegistry()
    registry.register_provider(a, models=claims["a"])
    registry.register_provider(b, models="*")
    registry.initialize()
    registry.watch_claims(lambda: repr(claims["a"]), lambda: [claims["a"], "*"])
    return registry, a, b


def test_a_model_learned_after_the_build_goes_to_the_endpoint_that_reported_it() -> None:
    claims: dict[str, Any] = {"a": ["m"]}
    registry, a, b = _registry(claims)
    assert registry.provider_for("x") is b
    before = registry._routes()._index

    claims["a"] = ["m", "x"]  # a refresh: endpoint a now reports x
    assert registry.provider_for("x") is a and registry.provider_for("m") is a
    assert before.resolve("llm", "x")[0].provider == "_Endpoint#1"  # the table a call had read is not touched


def test_a_refresh_that_cannot_be_built_keeps_the_table_that_serves() -> None:
    claims: dict[str, Any] = {"a": ["m"], "c": ["q"]}
    a, b, c = _Endpoint("a"), _Endpoint("b"), _Endpoint("c")
    registry = LLMProviderRegistry()
    for endpoint, claim in ((a, claims["a"]), (b, "*"), (c, claims["c"])):
        registry.register_provider(endpoint, models=claim)
    registry.initialize()
    registry.watch_claims(lambda: repr(claims), lambda: [claims["a"], "*", claims["c"]])

    claims["c"] = ["m", "z"]  # c now ties with a on m: the new table cannot be built
    assert registry.provider_for("m") is a and registry.provider_for("z") is b
    claims["c"] = ["z"]  # and the next refresh that can be built is taken
    assert registry.provider_for("z") is c


def test_refresh_routes_without_a_watch_builds_the_table_again_from_the_claims_it_has() -> None:
    registry = LLMProviderRegistry()
    a = _Endpoint("a")
    registry.register_provider(a, models="m")  # a bare name is one claim
    registry.register_provider(_Endpoint("b"), models=["n", ""])  # an empty name is no claim
    registry.refresh_routes()  # not initialized yet: it is initialized first
    assert registry.provider_for("m") is a
    with pytest.raises(KeyError, match="no llm_provider plugin owns model 'zz'"):
        registry.provider_for("zz")


async def test_a_call_goes_to_the_best_route_of_its_model_and_its_answer_comes_back() -> None:
    registry, a, b = _registry({"a": ["m"]})
    assert (await registry.achat_completion(model="m", messages=[]))["content"] == "a"
    assert (await registry.achat_completion(model="other", messages=[]))["content"] == "b"
    assert a.calls[0]["messages"] == [] and "_result" not in a.calls[0]
    assert registry.kind == "fake" and registry.providers() == [a, b]


async def test_a_failure_without_a_fallback_is_raised_as_the_provider_raised_it() -> None:
    boom = ClassifiedFailure("down", failure_class=FailureClass.UNAVAILABLE)
    registry = LLMProviderRegistry()
    registry.register_provider(_Endpoint("a", fail=boom), models="*")
    registry.register_provider(_Endpoint("b"), models=["m"])
    with pytest.raises(ClassifiedFailure) as raised:
        await registry.achat_completion(model="zzz", messages=[])
    assert raised.value is boom


async def test_a_model_no_provider_owns_is_a_key_error_when_the_only_claims_are_names() -> None:
    registry = LLMProviderRegistry()
    registry.register_provider(_Endpoint("a"), models=["m"])
    registry.register_provider(_Endpoint("b"), models=["n"])
    with pytest.raises(KeyError, match="no llm_provider plugin owns model 'q'"):
        await registry.achat_completion(model="q", messages=[])


async def test_alternates_follow_the_routes_of_the_model_asked_under_their_own_name() -> None:
    a, b = _Endpoint("a"), _Endpoint("b")
    seen: list[str] = []

    def alternates(model: str) -> tuple[str, list[tuple[str, str]]]:
        return model, [("backup", "backup-id")]

    def order(io: Any, routes: Any) -> list[Route]:
        seen.extend(r.provider for r in routes)
        return list(routes)

    registry = LLMProviderRegistry()
    registry.register_provider(a, models=["m"])
    registry.register_provider(b, models=["backup-id"])
    registry.configure(alternates=alternates, order=order)
    assert registry.provider_for("m") is a
    await registry.achat_completion(model="m", messages=[])
    assert seen == ["_Endpoint#0", via("_Endpoint#1", "backup-id")]
    routes = registry._routes().resolve("llm", "m")
    assert [(r.name, r.provider) for r in routes] == [("m", "_Endpoint#0"), ("backup", via("_Endpoint#1", "backup-id"))]
    assert registry._routes().names("llm")


def test_stop_stops_each_provider() -> None:
    stopped: list[str] = []

    class _Stoppable(_Endpoint, Lifecycle):
        def stop(self) -> None:
            stopped.append(self.name)

    registry = LLMProviderRegistry()
    registry.register_provider(_Stoppable("a"), models=["m"])
    registry.register_provider(_Stoppable("b"), models="*")
    registry.stop()
    assert stopped == ["a", "b"]
