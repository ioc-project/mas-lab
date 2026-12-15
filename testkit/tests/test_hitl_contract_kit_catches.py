#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The HITL contract kit is mutation-tested: each broken contract turns its named invariant red; registered pass."""

from __future__ import annotations

import threading
import time

import pytest
from mas.runtime.boundary.hitl.registry import HitlResolverRegistry
from mas.runtime.registry import get_registry
from mas.runtime.schema.hitl import HitlQuestionType
from mas.testkit.contracts.hitl_contract import (
    INVARIANTS,
    HitlContractConformance,
    HitlContractSubject,
    run_invariants,
)


class Good:
    """Registers the request, waits for a person, ends at the timeout and closes what it opened."""

    def __init__(self) -> None:
        self._registry = HitlResolverRegistry()

    def _register(self, kw, callback):
        self._registry.register(
            session_id=kw["session_id"],
            agent_id=kw["agent_id"],
            correlation_id=kw["correlation_id"],
            question=kw["question"],
            question_type=HitlQuestionType(kw["question_type"]),
            choices=list(kw["choices"]),
            context_data=dict(kw["context_data"]),
            resolver_callback=callback,
        )

    def request_approval(self, **kw):
        done, box = threading.Event(), {}

        def callback(choice, steering):
            box.update(choice=choice, steering=steering)
            done.set()
            return {"status": "resolved"}

        self._register(kw, callback)
        if not done.wait(kw.get("timeout")):
            return self._timed_out(kw)
        return self._answer(kw, box)

    def _timed_out(self, kw):
        try:
            self._registry.resolve(kw["session_id"], kw["agent_id"], kw["correlation_id"], choice="__timeout__")
        except KeyError:
            pass
        raise TimeoutError("timed out")

    def _answer(self, kw, box):
        return {"choice": box["choice"], "steering": box["steering"] or "", "resolved": True}


class NoChoice(Good):
    def _answer(self, kw, box):
        return {"answer": box["choice"]}


class NumberChoice(Good):
    def _answer(self, kw, box):
        return {"choice": len(box["choice"])}


class Unfaithful(Good):
    def _answer(self, kw, box):
        return {"choice": box["choice"].upper(), "steering": box["steering"]}


class ApprovesOnTimeout(Good):
    def _timed_out(self, kw):
        try:
            self._registry.resolve(kw["session_id"], kw["agent_id"], kw["correlation_id"], choice="__timeout__")
        except KeyError:
            pass
        return {"choice": "approve", "steering": ""}


class LeavesPending(Good):
    def _timed_out(self, kw):
        raise TimeoutError("timed out")


class Stale(Good):
    """Answers a key it has answered before with that first answer."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: dict = {}

    def request_approval(self, **kw):
        key = (kw["session_id"], kw["agent_id"], kw["correlation_id"])
        if key in self.seen:
            return self.seen[key]
        got = super().request_approval(**kw)
        self.seen[key] = got
        return got


class Crosstalk(Good):
    """Keeps the answer by session and agent, not by request, and reads it a moment after waking."""

    def __init__(self) -> None:
        super().__init__()
        self.answers: dict = {}

    def request_approval(self, **kw):
        done = threading.Event()

        def callback(choice, steering):
            self.answers[kw["session_id"], kw["agent_id"]] = {"choice": choice, "steering": steering}
            done.set()

        self._register(kw, callback)
        if not done.wait(kw.get("timeout")):
            return self._timed_out(kw)
        time.sleep(0.15)
        return dict(self.answers[kw["session_id"], kw["agent_id"]])


class Mutates(Good):
    def request_approval(self, **kw):
        kw["choices"].append("extra")
        kw["context_data"]["asked"] = True
        return super().request_approval(**kw)


class Reopens(Good):
    def request_approval(self, **kw):
        got = super().request_approval(**kw)
        self._register(kw, lambda choice, steering: None)
        return got


class AnswersAnyKey(Good):
    """Accepts an answer for a request near the one open: the key is compared by session only."""

    def __init__(self) -> None:
        super().__init__()

        class Loose(type(self._registry)):
            def resolve(this, session_id, agent_id, correlation_id, **kw):
                for key in list(this._pending):
                    if key[0] == session_id:
                        return super().resolve(*key, **kw)
                raise KeyError("none")

        self._registry = Loose()


class ShowsOtherChoices(Good):
    def _register(self, kw, callback):
        super()._register({**kw, "choices": sorted(kw["choices"])}, callback)


class DropsAnswer(Good):
    """Takes an answer given before the wait for no answer at all."""

    def request_approval(self, **kw):
        done, box = threading.Event(), {}

        def callback(choice, steering):
            if not done.is_set() and getattr(self, "_waiting", False):
                box.update(choice=choice, steering=steering)
                done.set()

        self._register(kw, callback)
        self._waiting = False
        time.sleep(0.1)
        self._waiting = True
        if not done.wait(kw.get("timeout")):
            return self._timed_out(kw)
        return self._answer(kw, box)


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(HitlContractSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (NoChoice, "HC-01"),
    (NumberChoice, "HC-01"),
    (Unfaithful, "HC-02"),
    (ApprovesOnTimeout, "HC-03"),
    (LeavesPending, "HC-04"),
    (Stale, "HC-05"),
    (Crosstalk, "HC-06"),
    (Mutates, "HC-07"),
    (Reopens, "HC-08"),
    (AnswersAnyKey, "HC-09"),
    (ShowsOtherChoices, "HC-10"),
    (DropsAnswer, "HC-11"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(HitlContractConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "hitl_contract")


@pytest.mark.parametrize("name", _registered())
def test_registered_contract_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("hitl_contract", name).load_class()
    rows = run_invariants(HitlContractSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []
