#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The governance judge kit is mutation-tested: each broken judge turns its named invariant red; the judge of the
runtime and a plain reference pass every invariant (so none is vacuous: each has a mutant and a passing subject)."""

from __future__ import annotations

from typing import Any

import pytest
from mas.runtime.contracts.governance import IngressGovDecision
from mas.runtime.contracts.governance_judge import GovernanceJudge, Verdict
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.governance import GovernanceAction
from mas.testkit.contracts.governance_judge import (
    INVARIANTS,
    GovernanceJudgeConformance,
    GovernanceJudgeSubject,
    chain_judge,
    run_invariants,
)
from mas.testkit.mocks.scripted_judge import ScriptedJudge

_DENY = {GovDecision.BLOCK, GovDecision.SKIP, GovDecision.TERMINATE, GovDecision.BLACKLIST}
_HOLD = {GovDecision.HITL, GovDecision.RETRY, GovDecision.MODIFY}


class _Reference:
    """The rules in a dozen lines, with a switch to break each one."""

    def __init__(self, egress: list[Any], ingress: list[Any], **broken: bool) -> None:
        self.egress, self.ingress, self.broken = egress, ingress, broken

    def judge_egress(self, view: Any, *, hitl_approved: bool) -> Any:
        hold = log = allow = None
        for plugin in self.egress:
            answer = plugin.evaluate_egress(view, config=None)
            decision, name, reason = answer
            if decision == GovDecision.HITL and hitl_approved:
                decision, name, reason = GovDecision.ALLOW, "hitl-override", "approved"
            if hitl_approved and self.broken.get("approval_lifts_all") and decision in (_HOLD | _DENY):
                decision, name, reason = GovDecision.ALLOW, "hitl-override", "approved"
            verdict = Verdict(decision, name, reason, client_text=bool(getattr(answer, "client_text", False)))
            if self.broken.get("forges_client_text"):
                verdict = Verdict(decision, name, reason, client_text=True)
            if self.broken.get("drops_client_text"):
                verdict = Verdict(decision, name, reason)
            if decision in _DENY and not self.broken.get("hold_beats_deny"):
                return verdict
            if decision in _HOLD and (hold is None or self.broken.get("last_hold")):
                hold = verdict
            elif decision == GovDecision.LOG:
                log = verdict
            else:
                allow = verdict
        if self.broken.get("hold_beats_deny"):
            for plugin in self.egress:
                answer = plugin.evaluate_egress(view, config=None)
                if answer[0] in _DENY and hold is None:
                    return answer
        if self.broken.get("allow_beats_log"):
            return hold or allow or log or Verdict(GovDecision.ALLOW, "chain", "empty")
        return hold or log or allow or Verdict(GovDecision.ALLOW, "chain", "empty")

    def judge_ingress(self, view: Any, *, skip_hitl: bool) -> IngressGovDecision:
        for plugin in self.ingress:
            decision = plugin.evaluate_ingress(view, config=None)
            if decision.chain == "continue":
                continue
            if skip_hitl and decision.action == GovernanceAction.HITL and not self.broken.get("skip_stops"):
                continue
            return decision
        return IngressGovDecision(action=GovernanceAction.ALLOW)

    def check_hitl_answer(self, request: Any, resolve: Any) -> Any:
        for plugin in self.egress:
            try:
                verdict = plugin.evaluate_hitl_resolve(request, resolve)
            except Exception:  # noqa: BLE001
                return None if self.broken.get("check_error_stands") else (GovDecision.BLOCK, "failed", "failed")
            if verdict is not None:
                return verdict
        return None

    def admission_refusal(self, op: str, cid: int | None, *, internal: bool = False) -> str | None:
        found = [p.admission_refusal(op, cid, config=None, internal=internal) for p in self.egress]
        found = [text for text in found if text is not None]
        if self.broken.get("last_ceiling"):
            return found[-1] if found else None
        return found[0] if found else None


class _Raising(_Reference):
    def judge_egress(self, view: Any, *, hitl_approved: bool) -> Any:
        try:
            return super().judge_egress(view, hitl_approved=hitl_approved)
        except Exception:  # noqa: BLE001
            return Verdict(GovDecision.ALLOW, "swallowed", "ignored the failure")


def _maker(cls: type = _Reference, **broken: bool):
    return lambda egress, ingress: cls(egress, ingress, **broken)


def verdict(make, inv_id: str) -> str:
    rows = run_invariants(GovernanceJudgeSubject(make, "subject"), [inv_id])
    return rows[0][2] if rows else "skip"


class TestTheJudgeOfTheRuntime(GovernanceJudgeConformance):
    make = staticmethod(chain_judge)


class TestAPlainReference(GovernanceJudgeConformance):
    make = staticmethod(_maker())


def test_the_judge_of_the_runtime_is_a_governance_judge() -> None:
    assert isinstance(chain_judge([], []), GovernanceJudge)
    assert isinstance(ScriptedJudge(), GovernanceJudge)


MUTANTS = [
    ("JUDGE-01", _maker(hold_beats_deny=True)),
    ("JUDGE-02", _maker(last_hold=True)),
    ("JUDGE-03", _maker(allow_beats_log=True)),
    ("JUDGE-04", _maker(approval_lifts_all=True)),
    ("JUDGE-06", _maker(_Raising)),
    ("JUDGE-07", _maker(skip_stops=True)),
    ("JUDGE-08", _maker(forges_client_text=True)),
    ("JUDGE-08", _maker(drops_client_text=True)),
    ("JUDGE-09", _maker(check_error_stands=True)),
    ("JUDGE-10", _maker(last_ceiling=True)),
]


@pytest.mark.parametrize(("inv_id", "make"), MUTANTS, ids=[f"{i}-{n}" for n, (i, _) in enumerate(MUTANTS)])
def test_a_broken_judge_fails_its_invariant(inv_id: str, make) -> None:
    assert verdict(make, inv_id) == "fail"


def _rule_maker(ignores_declaration: bool = False, ignores_option: bool = False, takes_all: bool = False):
    from mas.runtime.contracts.governance import GovTransitionFilter
    from mas.runtime.edge.gov_chain import RegisteredIngressPlugin

    def rule(plugin: Any, cfg: Any, *, priority: int = 0) -> Any:
        declared = "ingress_hitl" in getattr(plugin, "CAPABILITIES", ())
        if not (declared or ignores_declaration) or not (cfg.get("hitl_on_tool_result") or ignores_option):
            return None
        kinds = () if takes_all else ("TOOL_RESULT",)
        return RegisteredIngressPlugin(
            plugin=plugin, filter=GovTransitionFilter(hook="ingress", response_kind=kinds), priority=priority
        )

    return rule


@pytest.mark.parametrize(
    "broken",
    [{"ignores_declaration": True}, {"ignores_option": True}, {"takes_all": True}],
    ids=lambda b: next(iter(b)),
)
def test_a_broken_ingress_rule_fails_judge_11(broken: dict) -> None:
    subject = GovernanceJudgeSubject(chain_judge, "subject", ingress_rule=_rule_maker(**broken))
    assert [row[2] for row in run_invariants(subject, ["JUDGE-11"])] == ["fail"]


def test_a_judge_that_holds_an_empty_chain_fails_judge_05() -> None:
    class Holds(_Reference):
        def judge_egress(self, view: Any, *, hitl_approved: bool) -> Any:
            if not self.egress:
                return Verdict(GovDecision.HITL, "empty", "held")
            return super().judge_egress(view, hitl_approved=hitl_approved)

    assert verdict(_maker(Holds), "JUDGE-05") == "fail"


def test_every_invariant_has_a_mutant_and_the_reference_passes_them_all() -> None:
    assert {inv for inv, _ in MUTANTS} | {"JUDGE-05", "JUDGE-11"} == set(INVARIANTS)
    assert [row for row in run_invariants(GovernanceJudgeSubject(chain_judge, "runtime")) if row[2] != "ok"] == []
