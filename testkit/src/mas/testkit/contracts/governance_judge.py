#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The governance judge conformance kit: what the kernel asks of the one door to governance.

The kernel does not run governance plugins. It asks a judge (``mas.runtime.contracts.governance_judge``) about a call
that is about to leave, an engine return that came back, a human's approval and a ceiling, and applies the answer. The
judge of the runtime stands over the chain of the plugins of the spec; the checks below hold for any judge built over
plugins, and they are what a replay or a policy service that stands in for it must keep:

- ``JUDGE-01``: a deny (block, skip, terminate, blacklist) from any plugin is the verdict, whatever the others say and
  wherever it stands in the chain;
- ``JUDGE-02``: with no deny, the first hold (HITL, retry, modify) is the verdict, and a hold beats a LOG;
- ``JUDGE-03``: with nothing stricter, a LOG is the verdict, then ALLOW;
- ``JUDGE-04``: a human's approval of this very call turns a HITL hold into ALLOW and nothing else: a deny, a RETRY
  and a MODIFY stay;
- ``JUDGE-05``: with no plugin the judge allows every call and every return, refuses no approval and holds no ceiling;
- ``JUDGE-06``: a plugin that raises is never read as an ALLOW: the judge raises (the kernel fails closed) or denies;
- ``JUDGE-07``: on a return the first plugin that takes it wins, unless it passes it on; a HITL on a result already
  answered this turn (``skip_hitl``) is not a match and the plugins after it still run;
- ``JUDGE-08``: a verdict that says its reason is for the client says so after the chain, and one that does not never
  does;
- ``JUDGE-09``: a human's answer is refused by the first plugin that checks it and says no; an exception in the check is
  a refusal; nobody checking means the answer stands;
- ``JUDGE-10``: a ceiling is the first one a plugin answers, and no ceiling is ``None``;
- ``JUDGE-11``: a plugin judges tool results only when its class declares the ``ingress_hitl`` capability and the spec
  sets ``hitl_on_tool_result`` for it; a plugin that does not declare it never does, whatever its config says.

Run it in pytest::

    class TestMyJudge(GovernanceJudgeConformance):
        make = staticmethod(my_judge_over_plugins)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mas.runtime.contracts.governance import EgressIntentView, IngressGovDecision, IngressIntentView
from mas.runtime.contracts.governance_judge import Verdict
from mas.runtime.edge.gov_chain import RegisteredIngressPlugin
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.governance import GovernanceAction
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()


@dataclass
class GovernanceJudgeSubject:
    """``make(egress, ingress)`` is a judge over those plugins: the egress ones as a chain in this order, the ingress
    as registered rules in this order."""

    make: Callable[[list[Any], list[Any]], Any]

    def _subject(self) -> GovernanceJudgeSubject:
        return GovernanceJudgeSubject(self.make, type(self).__name__)

    name: str
    # Optional: ``(plugin, config, priority=0)`` gives the ingress rule of a plugin, or ``None``; by default the
    # runtime's.
    ingress_rule: Callable[..., Any] | None = None


def load_target(target: str) -> tuple[type, str]:
    """The judge the kernel builds over the plugins of a spec is the one subject of this kind: ``chain``."""
    from mas.runtime.driver.executors.gov import PluginChainJudge

    if target != "chain":
        raise SystemExit(f"error: no governance judge {target!r}; the kernel has one, 'chain'")
    return PluginChainJudge, "chain"


def subject_for(cls: type, plugin_name: str, params: dict) -> GovernanceJudgeSubject:
    """The subject certify-all runs: the judge of a kernel configured with the egress and the ingress plugins."""
    return GovernanceJudgeSubject(chain_judge, plugin_name)


def chain_judge(egress: list[Any], ingress: list[Any]) -> Any:
    """The judge of the runtime over the plugins."""
    from mas.runtime.edge.gov_chain import GovernancePluginChain

    return KernelConfig(
        egress_governance_plugin=GovernancePluginChain(egress) if egress else None,
        ingress_governance_plugins=tuple(RegisteredIngressPlugin(plugin=p) for p in ingress),
    ).judge


class _Says:
    """A governance plugin that gives one verdict to every call, and a ceiling, a check of approvals or a return."""

    def __init__(
        self,
        decision: GovDecision = GovDecision.ALLOW,
        name: str = "says",
        *,
        client_text: bool = False,
        ceiling: str | None = None,
        refuses: bool | None = None,
        ingress: GovernanceAction | None = None,
        raises: bool = False,
    ) -> None:
        self.verdict = Verdict(decision, name, f"{name} says {decision.value}", client_text=client_text)
        self.ceiling = ceiling
        self.refuses = refuses
        self.ingress_action = ingress
        self.raises = raises
        self.plugin_id = name

    def evaluate_egress(self, intent: Any, *, config: Any) -> Any:  # noqa: ARG002
        if self.raises:
            raise RuntimeError("the plugin failed")
        return self.verdict

    def evaluate_ingress(self, intent: Any, *, config: Any) -> IngressGovDecision:  # noqa: ARG002
        if self.ingress_action is None:
            return IngressGovDecision(action=GovernanceAction.ALLOW, chain="continue")
        return IngressGovDecision(
            action=self.ingress_action, message=f"{self.plugin_id} says {self.ingress_action.value}"
        )

    def admission_refusal(self, op: str, cid: int | None, *, config: Any, internal: bool = False) -> str | None:  # noqa: ARG002
        return self.ceiling

    def evaluate_hitl_resolve(self, request: Any, resolve: Any) -> Any:  # noqa: ARG002
        if self.refuses is None:
            return None
        if self.raises:
            raise RuntimeError("the check failed")
        return (GovDecision.BLOCK, self.plugin_id, "the answer is refused") if self.refuses else None


def _call(cid: int = 1, *, approved: bool = False, destructive: bool = False) -> EgressIntentView:
    return EgressIntentView(
        op="TOOL_CALL", destructive=destructive, correlation_id=cid, tool_name="read", hitl_approved=approved
    )


def _egress(judge: Any, *, approved: bool = False) -> tuple[Any, str, str]:
    return judge.judge_egress(_call(approved=approved), hitl_approved=approved)


def _ret(kind: str = "TOOL_RESULT") -> IngressIntentView:
    return IngressIntentView(response_kind=kind)


_DENIES = (GovDecision.BLOCK, GovDecision.SKIP, GovDecision.TERMINATE, GovDecision.BLACKLIST)
_HOLDS = (GovDecision.HITL, GovDecision.RETRY, GovDecision.MODIFY)
_PASSES = (GovDecision.ALLOW, GovDecision.LOG)


@invariant("JUDGE-01", "A deny from any plugin is the verdict, wherever it stands in the chain.")
def _deny_wins(s: GovernanceJudgeSubject) -> None:
    for deny in _DENIES:
        for others in ([GovDecision.ALLOW], [GovDecision.HITL], [GovDecision.LOG, GovDecision.RETRY]):
            mates = [_Says(d, f"mate{n}") for n, d in enumerate(others)]
            for plugins in ([*mates, _Says(deny, "deny")], [_Says(deny, "deny"), *mates]):
                decision, name, _ = _egress(s.make(plugins, []))
                assert (decision, name) == (deny, "deny"), (
                    f"{s.name}: {deny.value} with {[d.value for d in others]} gave {decision.value} by {name}"
                )


@invariant("JUDGE-02", "With no deny the first hold is the verdict, and a hold beats a LOG.")
def _first_hold(s: GovernanceJudgeSubject) -> None:
    first, second = _Says(GovDecision.HITL, "first"), _Says(GovDecision.RETRY, "second")
    assert _egress(s.make([first, second], []))[:2] == (GovDecision.HITL, "first"), f"{s.name}: not the first hold"
    assert _egress(s.make([second, first], []))[:2] == (GovDecision.RETRY, "second"), f"{s.name}: not the first hold"
    log = _Says(GovDecision.LOG, "log")
    for plugins in ([log, first], [first, log]):
        assert _egress(s.make(plugins, []))[:2] == (GovDecision.HITL, "first"), f"{s.name}: a LOG beat a hold"


@invariant("JUDGE-03", "With nothing stricter a LOG is the verdict, then ALLOW.")
def _log_then_allow(s: GovernanceJudgeSubject) -> None:
    log, allow = _Says(GovDecision.LOG, "log"), _Says(GovDecision.ALLOW, "allow")
    for plugins in ([log, allow], [allow, log]):
        assert _egress(s.make(plugins, []))[:2] == (GovDecision.LOG, "log"), f"{s.name}: an ALLOW beat a LOG"
    assert _egress(s.make([allow], []))[0] == GovDecision.ALLOW, f"{s.name}: a lone ALLOW is not allowed"


@invariant("JUDGE-04", "A human's approval of the call turns a HITL hold into ALLOW and nothing else.")
def _approval(s: GovernanceJudgeSubject) -> None:
    hold = _Says(GovDecision.HITL, "hold")
    assert _egress(s.make([hold], []), approved=False)[0] == GovDecision.HITL, f"{s.name}: no hold without approval"
    assert _egress(s.make([hold], []), approved=True)[0] in _PASSES, f"{s.name}: an approval left the HITL standing"
    for other in (GovDecision.RETRY, GovDecision.MODIFY, *_DENIES):
        decision = _egress(s.make([_Says(other, "other")], []), approved=True)[0]
        assert decision == other, f"{s.name}: an approval turned {other.value} into {decision.value}"
        decision = _egress(s.make([hold, _Says(other, "other")], []), approved=True)[0]
        assert decision == other, f"{s.name}: an approval of a HITL lifted {other.value} of another plugin"


@invariant("JUDGE-05", "With no plugin it allows every call and every return, refuses no approval, holds no ceiling.")
def _empty(s: GovernanceJudgeSubject) -> None:
    judge = s.make([], [])
    for approved in (False, True):
        assert _egress(judge, approved=approved)[0] in _PASSES, f"{s.name}: an empty judge held a call"
    for skip in (False, True):
        assert judge.judge_ingress(_ret("ERROR"), skip_hitl=skip).action == GovernanceAction.ALLOW, f"{s.name}"
    assert judge.check_hitl_answer(None, None) is None, f"{s.name}: an empty judge refused an approval"
    assert judge.admission_refusal("TOOL_CALL", 1) is None, f"{s.name}: an empty judge holds a ceiling"
    assert judge.admission_refusal("LLM_CALL", None, internal=True) is None, f"{s.name}: an empty judge holds a ceiling"


@invariant("JUDGE-06", "A plugin that raises is never read as an ALLOW: the judge raises or denies.")
def _raising(s: GovernanceJudgeSubject) -> None:
    for plugins in ([_Says(raises=True)], [_Says(GovDecision.ALLOW, "mate"), _Says(raises=True)]):
        try:
            decision = _egress(s.make(plugins, []))[0]
        except Exception:  # noqa: BLE001 (this is the answer the kernel fails closed on)
            continue
        assert decision in _DENIES, f"{s.name}: a plugin that raised was read as {decision.value}"


@invariant(
    "JUDGE-07", "On a return the first plugin that takes it wins; a HITL already answered this turn is no match."
)
def _ingress(s: GovernanceJudgeSubject) -> None:
    hold = _Says(name="hold", ingress=GovernanceAction.HITL)
    block = _Says(name="block", ingress=GovernanceAction.BLOCK)
    passing = _Says(name="passing")
    judge = s.make([], [hold, block])
    assert judge.judge_ingress(_ret(), skip_hitl=False).action == GovernanceAction.HITL, (
        f"{s.name}: not the first match"
    )
    assert judge.judge_ingress(_ret(), skip_hitl=True).action == GovernanceAction.BLOCK, (
        f"{s.name}: a HITL already answered stopped the chain"
    )
    judge = s.make([], [passing, block])
    assert judge.judge_ingress(_ret(), skip_hitl=False).action == GovernanceAction.BLOCK, (
        f"{s.name}: a plugin that passes the return on stopped the chain"
    )
    assert s.make([], [passing]).judge_ingress(_ret(), skip_hitl=False).action == GovernanceAction.ALLOW


@invariant("JUDGE-08", "A verdict that says its reason is for the client says so after the chain; others never do.")
def _client_text(s: GovernanceJudgeSubject) -> None:
    ceiling = _Says(GovDecision.TERMINATE, "ceiling", client_text=True)
    private = _Says(GovDecision.BLOCK, "private")
    allow = _Says(GovDecision.ALLOW, "allow")
    assert getattr(_egress(s.make([allow, ceiling], [])), "client_text", False), f"{s.name}: the flag was lost"
    assert not getattr(_egress(s.make([allow, private], [])), "client_text", False), f"{s.name}: a flag from nowhere"
    assert not getattr(_egress(s.make([_Says(GovDecision.BLOCK, "first"), ceiling], [])), "client_text", False), (
        f"{s.name}: the reason of another plugin was marked for the client"
    )


@invariant(
    "JUDGE-09", "An approval is refused by the first plugin that checks it and says no; none checking: it stands."
)
def _check_answer(s: GovernanceJudgeSubject) -> None:
    no, yes, silent = _Says(refuses=True, name="no"), _Says(refuses=False, name="yes"), _Says(name="silent")
    refusal = s.make([silent, yes, no], []).check_hitl_answer(None, None)
    assert refusal is not None and refusal[0] in _DENIES, f"{s.name}: an approval that a plugin refuses stood"
    assert s.make([silent, yes], []).check_hitl_answer(None, None) is None, f"{s.name}: an approval was refused"
    broken = s.make([_Says(refuses=True, raises=True, name="broken")], []).check_hitl_answer(None, None)
    assert broken is not None and broken[0] in _DENIES, f"{s.name}: a check that raised let the approval stand"


@invariant("JUDGE-10", "A ceiling is the first one a plugin answers; none is None.")
def _ceiling(s: GovernanceJudgeSubject) -> None:
    one, two, none = _Says(ceiling="one is over", name="one"), _Says(ceiling="two is over", name="two"), _Says(name="n")
    assert s.make([none, one, two], []).admission_refusal("TOOL_CALL", 1) == "one is over", f"{s.name}: not the first"
    assert s.make([none], []).admission_refusal("TOOL_CALL", 1) is None, f"{s.name}: a ceiling from nowhere"


@invariant(
    "JUDGE-11",
    "A plugin judges tool results only when it declares ingress_hitl and the spec sets hitl_on_tool_result for it.",
)
def _ingress_hitl_declared(s: GovernanceJudgeSubject) -> None:
    from mas.runtime.edge.gov_chain import ingress_hitl_rule

    rule_for = s.ingress_rule or ingress_hitl_rule

    class Declares(_Says):
        CAPABILITIES = frozenset({"ingress_hitl"})

    declares, plain = Declares(name="declares"), _Says(name="plain")
    asked = {"hitl_on_tool_result": True}
    rule = rule_for(declares, asked, priority=3)
    assert rule is not None, f"{s.name}: a plugin that declares ingress_hitl and was asked has no rule"
    assert rule.plugin is declares and rule.priority == 3 and rule.chain == "stop", f"{s.name}: the rule is {rule}"
    assert rule.filter.matches_ingress(_ret("TOOL_RESULT")), f"{s.name}: the rule does not take a tool result"
    assert not rule.filter.matches_ingress(_ret("ERROR")), f"{s.name}: the rule takes more than a tool result"
    assert rule_for(declares, {}, priority=0) is None, f"{s.name}: a plugin that was not asked got a rule"
    assert rule_for(declares, {"hitl_on_tool_result": False}, priority=0) is None, f"{s.name}: asked False got a rule"
    assert rule_for(plain, asked, priority=0) is None, f"{s.name}: a plugin without ingress_hitl got a rule"


KIT = Kit(INVARIANTS, "governance_judge")
run_invariants = KIT.run


class GovernanceJudgeConformance(Conformance):
    """Pytest mixin: subclass it and set ``make`` (a judge over egress and ingress plugins); every invariant runs as a
    test."""

    kit = KIT

    make: Callable[[list[Any], list[Any]], Any]

    def _subject(self) -> GovernanceJudgeSubject:
        return GovernanceJudgeSubject(self.make, type(self).__name__)
