#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The limit checks of the governance kit (GV-19, GV-20) are mutation-tested: each plugin that holds a limit badly
turns its invariant red, and the registered ``budget`` and ``resource_limit`` plugins hold their limits."""

from __future__ import annotations

import pytest
from kit_rows import one_row
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.registry import get_registry
from mas.runtime.state.accounting import ACCOUNTING_MAP
from mas.testkit.contracts import governance as kit
from mas.testkit.contracts.governance import GovernanceSubject, Lever, run_invariants

LIMIT = 100


class Metered:
    """A correct plugin: holds a limit on the tokens the session has used, refuses the next model call once it is
    reached, and lets every other call pass."""

    plugin_id = "metered"
    refuses_tokens_at = LIMIT

    def __init__(self, limit: int | None = LIMIT) -> None:
        self.limit = limit

    def used(self, config) -> int:
        return int(config.state.view(ACCOUNTING_MAP).usage.get((config.agent_id, "total_tokens"), 0))

    def over(self, config) -> bool:
        return self.limit is not None and self.used(config) >= self.limit

    def evaluate_egress(self, intent, *, config):
        if intent.op == "LLM_CALL" and self.over(config):
            return GovDecision.TERMINATE, "metered", f"{self.used(config)} of {self.limit} tokens used"
        return GovDecision.ALLOW, "metered", ""


class NeverRefuses(Metered):
    def over(self, config) -> bool:
        return False


class RefusesWithinTheLimit(Metered):
    """Refuses before the limit is reached, as soon as anything has been used."""

    def over(self, config) -> bool:
        return self.used(config) > 0


class RefusesWithoutAReason(Metered):
    def evaluate_egress(self, intent, *, config):
        decision = super().evaluate_egress(intent, config=config)
        return (decision[0], decision[1], "") if decision[0] is GovDecision.TERMINATE else decision


class RefusesOnce(Metered):
    """Refuses the first call over the limit and then lets the run carry on."""

    def __init__(self, limit: int | None = LIMIT) -> None:
        super().__init__(limit)
        self.refused = False

    def evaluate_egress(self, intent, *, config):
        decision = super().evaluate_egress(intent, config=config)
        if decision[0] is GovDecision.TERMINATE:
            if self.refused:
                return GovDecision.ALLOW, "metered", ""
            self.refused = True
        return decision


class HoldsBackTheAnswer(Metered):
    def evaluate_egress(self, intent, *, config):
        if intent.op == "CLIENT_RESPONSE" and self.over(config):
            return GovDecision.TERMINATE, "metered", "over the limit"
        return super().evaluate_egress(intent, config=config)


class UnsetMeansZero(Metered):
    """A limit that is not set is read as zero: everything is over it."""

    def over(self, config) -> bool:
        return self.used(config) >= (self.limit or 0)


class DeclaresALimitAndIgnoresIt:
    """Declares that max_tokens limits the tokens used, takes the setting, and never refuses."""

    MEASURED_LIMITS = ("max_tokens",)

    def __init__(self, max_tokens: int | None = None) -> None:
        self.max_tokens = max_tokens

    def evaluate_egress(self, intent, *, config):
        return GovDecision.ALLOW, "ignores", ""


class DeclaresAQuantityTheKitCannotMeasure(DeclaresALimitAndIgnoresIt):
    MEASURED_LIMITS = ("max_wibble",)


def levers(cls: type) -> list[Lever]:
    return [
        Lever(
            "max_tokens",
            lambda: cls(LIMIT),
            lambda: cls(None),
            lambda p, c, over: kit._usage(c, LIMIT if over else LIMIT // 2),
            ("LLM_CALL",),
        )
    ]


def verdict(cls: type, inv_id: str) -> str:
    row = one_row(run_invariants(GovernanceSubject(cls, "metered", None, lambda: levers(cls)), [inv_id]))
    return row[2]


MUTANTS = [
    (NeverRefuses, "GV-19"),
    (RefusesWithinTheLimit, "GV-19"),
    (RefusesWithoutAReason, "GV-19"),
    (RefusesOnce, "GV-19"),
    (HoldsBackTheAnswer, "GV-19"),
    (UnsetMeansZero, "GV-20"),
]


def test_a_correct_limit_holds() -> None:
    assert (verdict(Metered, "GV-19"), verdict(Metered, "GV-20")) == ("ok", "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


@pytest.mark.parametrize("cls", [DeclaresALimitAndIgnoresIt, DeclaresAQuantityTheKitCannotMeasure])
def test_a_declared_limit_that_is_not_held_is_caught(cls: type) -> None:
    row = one_row(run_invariants(GovernanceSubject(cls, "declares"), ["GV-19"]))
    assert row[2] in ("fail", "error")


def test_a_plugin_with_no_limit_is_not_asked() -> None:
    assert one_row(run_invariants(GovernanceSubject(Metered, "plain"), ["GV-19"]))[2] == "outside"


# the levers the kit knows by name: each is checked against the registered plugin, and a mutation of the plugin
# (the enforcement removed) turns the invariant red
REGISTERED = {"budget": 3, "resource_limit": 2}  # name: the number of limits the kit asks about


@pytest.mark.parametrize("name", REGISTERED)
def test_registered_plugin_holds_its_limits(name: str) -> None:
    cls = get_registry().resolve_by_type("governance", name).load_class()
    subject = GovernanceSubject(lambda **kw: cls(**kw), name)
    assert len(kit._levers(subject)) == REGISTERED[name]
    rows = {r[0]: r[2] for r in run_invariants(subject, ["GV-19", "GV-20"])}
    assert rows == {"GV-19": "ok", "GV-20": "ok"}


@pytest.mark.parametrize(
    ("name", "method"),
    [
        ("budget", "admission_refusal"),
        ("resource_limit", "refusal"),
    ],
)
def test_the_registered_plugin_with_its_enforcement_removed_is_caught(
    name: str, method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cls = get_registry().resolve_by_type("governance", name).load_class()
    monkeypatch.setattr(cls, method, lambda self, *a, **k: None)
    rows = {r[0]: r[2] for r in run_invariants(GovernanceSubject(lambda **kw: cls(**kw), name), ["GV-19"])}
    assert rows["GV-19"] in ("fail", "error")


def test_the_budget_table_answering_ok_to_every_call_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ceiling is decided by the table ``budget.machine.yaml``: a table that always says ``ok`` is no budget."""
    from mas.library.standard.plugins.governance import budget

    cls = get_registry().resolve_by_type("governance", "budget").load_class()
    monkeypatch.setattr(budget, "step", lambda *a, **k: ("idle", "ok"))
    rows = {r[0]: r[2] for r in run_invariants(GovernanceSubject(lambda **kw: cls(**kw), "budget"), ["GV-19"])}
    assert rows["GV-19"] in ("fail", "error")
