#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model router conformance kit.

A model router picks, for each call, which of the served models gets it. The choice is a name: the call goes out as it
always did. So the router must name a model the infra serves (or the one the call asked for), never raise anything but
:class:`RoutingError`, leave the request and the candidates as they were, give the same answers to two routers built
from the same params (it keeps no state a second process would need), read no environment variable, and order the
routes of a call (``order``) with the chosen model's routes first and every route kept once, the others in the order
given. Run the kit from the command line, ``mas-ctl verify --plugin model_router rules``, or in pytest::

    class TestMyRouter(ModelRouterConformance):
        plugin_class = MyRouter
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from unittest import mock

import jsonschema
import pytest
from mas.runtime.contracts.model_catalog import ModelInfo
from mas.runtime.contracts.model_router import RouteCandidate, RouteRequest, RoutingError
from mas.runtime.contracts.route_table import Route
from mas.testkit.contracts.base import make_registry, run_all

INVARIANTS, invariant = make_registry()

_TEXT = {"text"}
_IMAGE_MESSAGE = {
    "role": "user",
    "content": [{"type": "text", "text": "what is this"}, {"type": "image", "media_type": "image/png", "data": "AAAA"}],
}


def candidates() -> list[RouteCandidate]:
    """Three served models with what a catalog knows of them: a small local one, a strong one that sees images, a
    mini."""
    return [
        RouteCandidate(
            model="gemma4",
            hints=("cheap", "local"),
            info=ModelInfo(name="gemma4", context_window=8192, modalities={"input": ("text",), "output": ("text",)}),
            leaf="gw",
        ),
        RouteCandidate(
            model="gpt-4o",
            alias="gw-gpt-4o",
            hints=("strong", "vision"),
            info=ModelInfo(
                name="gpt-4o", context_window=128000, modalities={"input": ("text", "image"), "output": ("text",)}
            ),
            leaf="gw",
        ),
        RouteCandidate(
            model="o4-mini", hints=("small",), info=ModelInfo(name="o4-mini", context_window=200000), leaf="gw"
        ),
    ]


def requests() -> list[RouteRequest]:
    """A short text call, one with an image, one that offers tools, and a long prompt; each asks for a served model."""
    long_text = "word " * 1200
    return [
        RouteRequest(model="gemma4", messages=[{"role": "user", "content": "hi"}]),
        RouteRequest(model="gpt-4o", messages=[_IMAGE_MESSAGE], modalities=frozenset({"text", "image"})),
        RouteRequest(model="gemma4", messages=[{"role": "user", "content": "go"}], tools=True),
        RouteRequest(model="o4-mini", messages=[{"role": "user", "content": long_text}]),
    ]


@dataclass
class ModelRouterSubject:
    cls: Callable[[], Any]
    name: str
    params: dict[str, Any] | None = None

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        if self.params is not None:
            return [self.params]
        return [dict(e) for e in self.schema().get("examples") or [{}]]

    def router(self, params: dict[str, Any] | None = None) -> Any:
        return self.cls().from_spec(params if params is not None else self.examples()[0])


def _answers(router: Any) -> list[str]:
    served = candidates()
    return [router.route(request, served) for request in requests()]


def _routes(models: list[str]) -> list[Route]:
    """Two providers per model: the order a table gives, which ``order`` must keep for the models it does not pick."""
    pairs = [(m, p) for m in models for p in "ab"]
    return [Route("llm", m, f"{m}@{p}", priority=10 - i) for i, (m, p) in enumerate(pairs)]


@invariant(
    "MR-01",
    "It declares a valid JSON Schema for an object, its examples fit and a parameter nothing reads is refused.",
)
def _declares(s: ModelRouterSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert jsonschema.Draft7Validator(schema).is_valid(params), f"its own example {params} is refused"
        assert not jsonschema.Draft7Validator(schema).is_valid({**params, "__nope__": 1}), (
            "it accepts a parameter nothing reads"
        )


@invariant("MR-02", "route() names a model the infra serves, or the one the call asked for; never another name.")
def _names_a_served_model(s: ModelRouterSubject) -> None:
    served = {c.model for c in candidates()}
    for params in s.examples():
        router = s.router(params)
        for request, chosen in zip(requests(), _answers(router), strict=True):
            assert isinstance(chosen, str), f"{params}: it answered {chosen!r}, not a model name"
            assert chosen in served or chosen == request.model, (
                f"{params}: it chose {chosen!r}, which is not served ({sorted(served)}) nor what the call asked"
            )


@invariant("MR-03", "Only RoutingError leaves route(): a call no candidate fits is a RoutingError, not a KeyError.")
def _only_routing_error(s: ModelRouterSubject) -> None:
    for params in s.examples():
        router = s.router(params)
        for request in requests():
            try:
                router.route(request, [])
            except RoutingError:
                pass


@invariant("MR-04", "route() leaves the request and the candidates as they were.")
def _leaves_inputs(s: ModelRouterSubject) -> None:
    for params in s.examples():
        router = s.router(params)
        for request in requests():
            served = candidates()
            messages = [dict(m) for m in request.messages]
            held = [(c.model, c.alias, c.hints) for c in served]
            router.route(request, served)
            assert [(c.model, c.alias, c.hints) for c in served] == held, f"{params}: it changed the candidates"
            assert [dict(m) for m in request.messages] == messages, f"{params}: it changed the messages"


@invariant(
    "MR-05", "Two routers built from the same params give the same answers: no state a second process would miss."
)
def _no_hidden_state(s: ModelRouterSubject) -> None:
    for params in s.examples():
        first = _answers(s.router(params))
        second = _answers(s.router(params))
        assert first == second, f"{params}: two routers built alike answered {first} and {second}"


class _Reads(dict):
    def __init__(self, *a: Any) -> None:
        super().__init__(*a)
        self.asked: list[str] = []

    def __getitem__(self, key: str) -> Any:
        self.asked.append(str(key))
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        self.asked.append(str(key))
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self.asked.append(str(key))
        return super().__contains__(key)


@invariant("MR-06", "It reads no environment variable, to build or to route.")
def _no_environment(s: ModelRouterSubject) -> None:
    for params in s.examples():
        env = _Reads(dict(os.environ))
        with mock.patch.object(os, "environ", env):
            _answers(s.router(params))
        assert not env.asked, f"{params}: it read the environment variable {env.asked[0]!r}"


@invariant(
    "MR-07",
    "order() keeps every route once, puts the routes of the model route() picks first and keeps the order of the rest.",
)
def _order(s: ModelRouterSubject) -> None:
    models = [c.model for c in candidates()]
    routes = _routes(models)
    for params in s.examples():
        router = s.router(params)
        for request in requests():
            ordered = list(router.order(request, routes, candidates()))
            assert sorted(r.id for r in ordered) == sorted(r.id for r in routes), (
                f"{params}: order() lost or repeated a route: {[r.id for r in ordered]}"
            )
            chosen = router.route(request, candidates())
            if chosen in models:
                head = [r for r in routes if r.name == chosen]
                assert ordered[: len(head)] == head, f"{params}: the routes of {chosen!r} are not first"
                assert ordered[len(head) :] == [r for r in routes if r.name != chosen], (
                    f"{params}: the other routes changed order"
                )
        assert list(router.order(requests()[0], routes[:1], candidates())) == routes[:1], (
            f"{params}: a single route was not returned as it is"
        )


@invariant("MR-08", "order() raises RoutingError as route() does, and answers with no candidates given.")
def _order_errors(s: ModelRouterSubject) -> None:
    routes = _routes([c.model for c in candidates()])
    for params in s.examples():
        router = s.router(params)
        for request in requests():
            try:
                router.order(request, routes)
            except RoutingError:
                pass


def subject_for(cls: type, plugin_name: str, params: dict) -> ModelRouterSubject:
    return ModelRouterSubject(lambda: cls, plugin_name, params or None)


def run_invariants(subject: ModelRouterSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class ModelRouterConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> ModelRouterSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return ModelRouterSubject(lambda: cls, self.plugin_name or cls.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
