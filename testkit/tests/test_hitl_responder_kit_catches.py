#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The HITL responder kit is mutation-tested: each broken responder turns its named invariant red; registered pass."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import pytest
from mas.library.standard.plugins.hitl.responders import (
    AutoApproveResponder,
    MultiOperatorHitlResponder,
    MultiOperatorState,
    OperatorPersona,
)
from mas.runtime.registry import get_registry
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import HitlResolve
from mas.testkit.contracts.hitl_responder import (
    INVARIANTS,
    HitlResponderConformance,
    HitlResponderSubject,
    run_invariants,
)


class Good(AutoApproveResponder):
    pass


class WrongId(Good):
    def resolve(self, request):
        got = super().resolve(request)
        return HitlResolve(
            request_id=request.request_id + 1, resolution=got.resolution, operator_context=got.operator_context
        )


class NotOffered(Good):
    def resolve(self, request):
        return HitlResolve(
            request_id=request.request_id,
            resolution=HitlResolveChoice.ALLOW,
            operator_context={"operator_id": self.operator_id},
        )


@dataclass
class Counting(Good):
    seen: int = field(default=0, init=False)

    def resolve(self, request):
        self.seen += 1
        got = super().resolve(request)
        if self.seen > 3 and request.offered_actions:
            return HitlResolve(
                request_id=request.request_id,
                resolution=request.offered_actions[-1],
                operator_context=got.operator_context,
            )
        return got


class Mutates(Good):
    def resolve(self, request):
        request.context_data["answered"] = True
        return super().resolve(request)


class Anonymous(Good):
    def resolve(self, request):
        got = super().resolve(request)
        return HitlResolve(request_id=got.request_id, resolution=got.resolution, operator_context={})


class Waits(Good):
    def resolve(self, request):
        time.sleep(2.5)
        return super().resolve(request)


class Restored(MultiOperatorHitlResponder):
    """A round of operators whose position is its declared state: it passes by being compared with a restore."""

    def __init__(self):
        ops = {"a": OperatorPersona("a"), "b": OperatorPersona("b", (HitlResolveChoice.BLOCK,))}
        super().__init__(operators=ops)


class Flips(Good):
    """Answers ALLOW the first time it is asked and BLOCK the next, whoever asks: not a function of the request."""

    n = 0

    @classmethod
    def reset(cls) -> None:
        cls.n = 0

    def resolve(self, request):
        type(self).n += 1
        choice = HitlResolveChoice.ALLOW if type(self).n % 2 else HitlResolveChoice.BLOCK
        return HitlResolve(
            request_id=request.request_id, resolution=choice, operator_context={"operator_id": self.operator_id}
        )


def verdict(cls: type, inv_id: str) -> str:
    if hasattr(cls, "reset"):
        cls.reset()
    (row,) = run_invariants(HitlResponderSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (WrongId, "HR-01"),
    (NotOffered, "HR-02"),
    (Counting, "HR-03"),
    (Mutates, "HR-04"),
    (Anonymous, "HR-05"),
    (Waits, "HR-06"),
    (WrongId, "HR-07"),
    (Flips, "HR-08"),
    (Flips, "HR-09"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_a_responder_with_declared_state_is_compared_with_its_restore() -> None:
    assert verdict(Restored, "HR-03") == "ok"
    assert MultiOperatorState is not None


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(HitlResponderConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "hitl_responder")


@pytest.mark.parametrize("name", _registered())
def test_registered_responder_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("hitl_responder", name).load_class()
    rows = run_invariants(HitlResponderSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []
