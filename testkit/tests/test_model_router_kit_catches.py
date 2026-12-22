#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model_router kit is mutation-tested: each broken router turns its named invariant red; the real one passes."""

from __future__ import annotations

import itertools
import os

from mas.library.standard.plugins.model_router.rules import RulesRouter
from mas.testkit.contracts.model_router import (
    INVARIANTS,
    ModelRouterConformance,
    ModelRouterSubject,
    run_invariants,
)


class TestRulesRouter(ModelRouterConformance):
    plugin_class = RulesRouter


def _red(cls: type) -> set[str]:
    report = run_invariants(ModelRouterSubject(lambda: cls, cls.__name__))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class BadSchema(RulesRouter):
    PARAMS_SCHEMA = {"type": "object", "examples": [{}]}


class NamesAStranger(RulesRouter):
    def route(self, request, candidates):  # noqa: ANN001, ANN201
        return "mystery-model" if request.tools else super().route(request, candidates)


class RaisesKeyError(RulesRouter):
    def route(self, request, candidates):  # noqa: ANN001, ANN201
        if not candidates:
            raise KeyError("no candidates")
        return super().route(request, candidates)


class ReordersCandidates(RulesRouter):
    def route(self, request, candidates):  # noqa: ANN001, ANN201
        out = super().route(request, candidates)
        if isinstance(candidates, list):
            candidates.reverse()
        return out


_TURNS = itertools.count()


class Alternates(RulesRouter):
    """State in the process, not in the router: two routers built alike no longer agree."""

    def route(self, request, candidates):  # noqa: ANN001, ANN201
        return candidates[next(_TURNS) % len(candidates)].model if candidates else request.model


class ReadsTheEnvironment(RulesRouter):
    def route(self, request, candidates):  # noqa: ANN001, ANN201
        return os.environ.get("ROUTER_FORCE_MODEL") or super().route(request, candidates)


class OrderDropsTheOthers(RulesRouter):
    def order(self, request, routes, candidates=()):  # noqa: ANN001, ANN201
        out = super().order(request, routes, candidates)
        return out[: max(1, len(out) // 2)] if len(routes) > 1 else out


class OrderPutsChosenLast(RulesRouter):
    def order(self, request, routes, candidates=()):  # noqa: ANN001, ANN201
        out = list(super().order(request, routes, candidates))
        return out[::-1]


class OrderSortsTheRest(RulesRouter):
    def order(self, request, routes, candidates=()):  # noqa: ANN001, ANN201
        out = list(super().order(request, routes, candidates))
        chosen = self.route(request, list(candidates) or [])
        head = [r for r in out if r.name == chosen]
        return head + sorted((r for r in out if r.name != chosen), key=lambda r: r.id, reverse=True)


class OrderNeedsCandidates(RulesRouter):
    def order(self, request, routes, candidates=()):  # noqa: ANN001, ANN201
        if not candidates:
            raise RuntimeError("order() wants the candidates")
        return super().order(request, routes, candidates)


def test_the_real_router_is_green() -> None:
    assert _red(RulesRouter) == set()


def test_each_mutant_turns_its_invariant_red() -> None:
    expected = {
        BadSchema: "MR-01",
        NamesAStranger: "MR-02",
        RaisesKeyError: "MR-03",
        ReordersCandidates: "MR-04",
        Alternates: "MR-05",
        ReadsTheEnvironment: "MR-06",
        OrderDropsTheOthers: "MR-07",
        OrderPutsChosenLast: "MR-07",
        OrderSortsTheRest: "MR-07",
        OrderNeedsCandidates: "MR-08",
    }
    for mutant, invariant_id in expected.items():
        assert invariant_id in _red(mutant), f"{mutant.__name__} did not turn {invariant_id} red"
    assert set(INVARIANTS) == {f"MR-0{i}" for i in range(1, 9)}
