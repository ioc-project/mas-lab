#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The governance kit is mutation-tested: each deliberately broken plugin must turn its named invariant red,
and every registered governance plugin must pass."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from kit_rows import one_row
from mas.runtime.boundary.gov.ingress_plugin import IngressGovDecision
from mas.runtime.boundary.gov.plugin import GovernancePluginChain
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.registry import get_registry
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.state.accounting import ACCOUNTING_MAP
from mas.runtime.state.fields import PluginState, Stateful, state_field
from mas.testkit.contracts.governance import (
    INVARIANTS,
    REGISTERED_PARAMS,
    GovernanceConformance,
    GovernanceSubject,
    run_invariants,
)

_COUNTED = ("TOOL_CALL", "LLM_CALL")


class Gate:
    """A correct plugin: blocks destructive calls and says why, lets the rest pass, retries failures.

    With a ``ceiling`` it also stops the call after the n-th of an operation, reading the session's own accounting, as
    the budget plugin does: it keeps nothing itself.
    """

    def __init__(self, ceiling=None):
        self.ceiling = ceiling

    def evaluate_egress(self, intent, *, config):
        if intent.destructive:
            return GovDecision.BLOCK, "gate", f"{intent.op} is destructive"
        if self.ceiling is not None and intent.op in _COUNTED:
            accounting = config.state.view(ACCOUNTING_MAP)
            if (intent.op, intent.correlation_id) not in accounting.seen and (
                accounting.calls.get((config.agent_id, intent.op), 0) >= self.ceiling
            ):
                return GovDecision.BLOCK, "gate", f"over the ceiling of {self.ceiling} calls"
        return GovDecision.ALLOW, "gate", ""

    def on_transition(self, transition):
        return None

    def evaluate_ingress(self, intent, *, config):
        if intent.response_kind == "ERROR":
            return IngressGovDecision(GovernanceAction.BLOCK, message="the engine failed")
        return IngressGovDecision(GovernanceAction.ALLOW)


class SpreadsBlacklist(Gate):
    """Blacklists the tool `a` and, once it has, every other tool as well."""

    def __init__(self, ceiling=None):
        super().__init__(ceiling)
        self.listed = False

    def evaluate_egress(self, intent, *, config):
        if intent.op == "TOOL_CALL" and (intent.tool_name == "a" or self.listed):
            self.listed = True
            return GovDecision.BLACKLIST, "gate", "off for the session"
        return super().evaluate_egress(intent, config=config)


def verdict_of(cls: type, inv_id: str) -> str:
    """The verdict of ``inv_id`` on a plugin that declares what it holds on its class."""
    return one_row(run_invariants(GovernanceSubject(cls, "gate"), [inv_id]))[2]


def verdict(cls: type, inv_id: str) -> str:
    limited = (lambda n: cls(n)) if cls in CEILINGS else None  # noqa: E731
    row = one_row(run_invariants(GovernanceSubject(cls, "gate", limited), [inv_id]))
    return row[2]


@dataclass
class Tally(PluginState):
    used: dict[str, int] = state_field(default_factory=dict, cumulative=True)
    seen: set[tuple[str, int]] = state_field(default_factory=set)


class Counts(Gate, Stateful):
    """A correct plugin that counts in the state it declares: each call once, however often it is judged again, and
    the count of real calls is not given back when the session goes back."""

    plugin_id = "counts"

    def __init__(self, ceiling=None):
        super().__init__(ceiling)
        self.state = self.fresh_state()

    def fresh_state(self):
        return Tally()

    def key(self, intent):
        return (intent.op, intent.correlation_id)

    def evaluate_egress(self, intent, *, config):
        if self.ceiling is None or intent.op not in _COUNTED:
            return GovDecision.ALLOW, "counts", ""
        key = self.key(intent)
        if key in self.state.seen:
            return GovDecision.ALLOW, "counts", "already counted"
        if self.state.used.get(intent.op, 0) >= self.ceiling:
            return GovDecision.BLOCK, "counts", f"over the ceiling of {self.ceiling} calls"
        self.state.used[intent.op] = self.state.used.get(intent.op, 0) + 1
        self.state.seen.add(key)
        return GovDecision.ALLOW, "counts", ""


class Raises(Gate):
    def evaluate_egress(self, intent, *, config):
        if intent.tool_arguments is None:
            raise KeyError("arguments")
        return super().evaluate_egress(intent, config=config)


class BadShape(Gate):
    def evaluate_egress(self, intent, *, config):
        return "ALLOW"


class NoPolicyName(Gate):
    def evaluate_egress(self, intent, *, config):
        return GovDecision.ALLOW, "", ""


class BlocksInSilence(Gate):
    def evaluate_egress(self, intent, *, config):
        return (GovDecision.BLOCK, "gate", "") if intent.destructive else (GovDecision.ALLOW, "gate", "")


class RepeatsArguments(Gate):
    def evaluate_egress(self, intent, *, config):
        if intent.destructive:
            return GovDecision.BLOCK, "gate", f"refused {intent.tool_arguments}"
        return GovDecision.ALLOW, "gate", ""


class Moody(Gate):
    n = 0

    def evaluate_egress(self, intent, *, config):
        Moody.n += 1
        return (GovDecision.BLOCK if Moody.n % 2 else GovDecision.ALLOW), "gate", "moody"


class EditsArguments(Gate):
    def evaluate_egress(self, intent, *, config):
        if intent.tool_arguments is not None:
            intent.tool_arguments["seen"] = True
        return super().evaluate_egress(intent, config=config)


class HoldsCeiling(Gate):
    n = 0

    def admission_refusal(self, op, cid, *, config, internal=False):
        HoldsCeiling.n += 1
        return f"over the ceiling ({HoldsCeiling.n})"


class FailureWithoutReason(Gate):
    def evaluate_ingress(self, intent, *, config):
        return (
            IngressGovDecision(GovernanceAction.BLOCK)
            if intent.response_kind == "ERROR"
            else super().evaluate_ingress(intent, config=config)
        )


class IngressNotAnAction(Gate):
    def evaluate_ingress(self, intent, *, config):
        return IngressGovDecision("BLOCK", message="x")


class Tires(Gate):
    def __init__(self) -> None:
        super().__init__()
        self.n = 0

    def evaluate_egress(self, intent, *, config):
        self.n += 1
        return (GovDecision.BLOCK, "gate", "tired") if self.n > 5 else super().evaluate_egress(intent, config=config)


class Unsaveable(Counts):
    """Keeps a value no JSON can hold."""

    def fresh_state(self):
        tally = Tally()
        tally.seen.add(("TOOL_CALL", object()))
        return tally


class Amnesiac(Gate):
    """Counts calls for its ceiling in an attribute: a restored plugin starts again from zero."""

    def __init__(self, ceiling=None):
        super().__init__(ceiling)
        self.used = {}

    def evaluate_egress(self, intent, *, config):
        if self.ceiling is None or intent.op not in _COUNTED:
            return GovDecision.ALLOW, "gate", ""
        if self.used.get(intent.op, 0) >= self.ceiling:
            return GovDecision.BLOCK, "gate", "over the ceiling"
        self.used[intent.op] = self.used.get(intent.op, 0) + 1
        return GovDecision.ALLOW, "gate", ""


class ForgetsTheBranch(Counts):
    """Its count is in the snapshot, but not as a count of real calls: a session taken back gives the calls back."""

    def fresh_state(self):
        @dataclass
        class Rewound(PluginState):
            used: dict[str, int] = state_field(default_factory=dict)
            seen: set[tuple[str, int]] = state_field(default_factory=set)

        return Rewound()


class CountsKinds(Counts):
    """Counts the kinds of call it has seen, not the calls: n identical calls are one."""

    def key(self, intent):
        return (intent.op, intent.tool_name)


class Remembers(Gate):
    """Refuses a call it judged before."""

    def __init__(self):
        super().__init__()
        self.judged = set()

    def evaluate_egress(self, intent, *, config):
        key = (intent.op, intent.correlation_id)
        if key in self.judged:
            return GovDecision.BLOCK, "gate", "judged before"
        self.judged.add(key)
        return super().evaluate_egress(intent, config=config)


class CountsConsults(Gate):
    """Blocks after twelve consultations: when a rule before it stops a call, it is not consulted, so its place
    in the chain changes what it says."""

    def __init__(self):
        super().__init__()
        self.consulted = 0

    def evaluate_egress(self, intent, *, config):
        self.consulted += 1
        if self.consulted > 12:
            return GovDecision.BLOCK, "gate", "consulted too often"
        return super().evaluate_egress(intent, config=config)


class HookChangesVerdicts(Gate):
    def __init__(self):
        super().__init__()
        self.watched = 0

    def on_transition(self, transition):
        self.watched += 1

    def evaluate_egress(self, intent, *, config):
        if self.watched > 3:
            return GovDecision.BLOCK, "gate", "it has seen too much"
        return super().evaluate_egress(intent, config=config)


class BlacklistsTheModel(Gate):
    def evaluate_egress(self, intent, *, config):
        if intent.op == "LLM_CALL":
            return GovDecision.BLACKLIST, "gate", "no more model calls"
        return super().evaluate_egress(intent, config=config)


CEILINGS = {Gate, Counts, Amnesiac, ForgetsTheBranch, CountsKinds}

MUTANTS = [
    (Unsaveable, "GV-09"),
    (Amnesiac, "GV-10"),
    (ForgetsTheBranch, "GV-11"),
    (CountsKinds, "GV-12"),
    (Remembers, "GV-13"),
    (CountsConsults, "GV-14"),
    (HookChangesVerdicts, "GV-15"),
    (BlacklistsTheModel, "GV-16"),
    (Tires, "GV-08"),
    (Raises, "GV-01"),
    (BadShape, "GV-01"),
    (NoPolicyName, "GV-01"),
    (BlocksInSilence, "GV-02"),
    (RepeatsArguments, "GV-03"),
    (Moody, "GV-04"),
    (EditsArguments, "GV-05"),
    (HoldsCeiling, "GV-06"),
    (FailureWithoutReason, "GV-07"),
    (IngressNotAnAction, "GV-07"),
    (SpreadsBlacklist, "GV-17"),
]


@pytest.mark.parametrize("cls", [Gate, Counts])
def test_correct_plugin_passes(cls: type) -> None:
    got = {i: verdict(cls, i) for i in INVARIANTS}
    assert got == {**dict.fromkeys(INVARIANTS, "ok"), "GV-06": "outside", "GV-19": "outside", "GV-20": "outside"}


def test_a_plugin_with_no_ceiling_skips_the_ceiling_checks() -> None:
    row = one_row(run_invariants(GovernanceSubject(Gate, "gate"), ["GV-10"]))
    assert row[2] == "outside"


class DeclaresACeiling(Gate):
    """Names the setting that caps its calls: the kit makes a plugin of n calls from it."""

    CALL_CEILING_PARAMS = ("ceiling",)


class DeclaresACeilingAndHoldsNone(DeclaresACeiling):
    def __init__(self, ceiling=None):
        super().__init__(None)


class EgressOnly:
    """Judges outgoing calls and nothing else: no ceiling, no hook of admission, ingress or transitions."""

    def evaluate_egress(self, intent, *, config):
        return GovDecision.ALLOW, "egress-only", ""


class IngressOnly:
    """Judges engine returns and no outgoing call."""

    def evaluate_ingress(self, intent, *, config):
        return IngressGovDecision(GovernanceAction.ALLOW)


def test_a_ceiling_the_plugin_declares_is_checked_from_its_settings() -> None:
    got = {i: verdict_of(DeclaresACeiling, i) for i in ("GV-10", "GV-11", "GV-12")}
    assert got == {"GV-10": "ok", "GV-11": "ok", "GV-12": "ok"}
    assert {verdict_of(DeclaresACeilingAndHoldsNone, i) for i in ("GV-10", "GV-11", "GV-12")} <= {"fail", "error"}


def test_a_plugin_is_held_only_to_the_hooks_it_has() -> None:
    always = {"GV-18"}
    egress = {
        i for i in INVARIANTS if i not in ("GV-06", "GV-07", "GV-10", "GV-11", "GV-12", "GV-15", "GV-19", "GV-20")
    }
    got = {i: verdict_of(EgressOnly, i) for i in INVARIANTS}
    assert {i for i, v in got.items() if v == "ok"} == egress
    assert {i for i, v in got.items() if v == "outside"} == set(INVARIANTS) - egress
    got = {i: verdict_of(IngressOnly, i) for i in INVARIANTS}
    assert {i for i, v in got.items() if v == "ok"} == {"GV-07"} | always
    assert {i for i, v in got.items() if v == "outside"} == set(INVARIANTS) - {"GV-07"} - always


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    # GV-18 is judged on the kernel's chain and GV-19, GV-20 on a plugin's limits: they have mutants in
    # test_governance_limits_kit_catches.py and test_a_chain_that_refuses_when_empty_is_caught
    assert {i for _, i in MUTANTS} | {"GV-18", "GV-19", "GV-20"} == set(INVARIANTS)


def test_a_chain_that_refuses_when_empty_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    # GV-18 is about the kernel's chain, so the mutant is a broken chain.
    real = GovernancePluginChain.evaluate_egress

    def refuses_when_empty(self, intent, *, config):
        if not self.plugins:
            return GovDecision.BLOCK, "chain", "nobody to say yes"
        return real(self, intent, config=config)

    monkeypatch.setattr(GovernancePluginChain, "evaluate_egress", refuses_when_empty)
    assert verdict(Gate, "GV-18") == "fail"


def test_a_kernel_whose_blacklist_covers_every_tool_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    # GV-17 also holds the kernel to the scope: a session-wide blacklist skips tools it never named.
    from mas.runtime.kernel import egress_gate
    from mas.runtime.kernel.state import QProduct

    real = egress_gate.authorize_scheduled_egress

    def wide(q: QProduct, run, config):
        if q.tool_blacklist:
            q.tool_blacklist = list({*q.tool_blacklist, q.pending_tool_name})
        return real(q, run, config)

    monkeypatch.setattr(egress_gate, "authorize_scheduled_egress", wide)
    assert verdict(Gate, "GV-17") == "fail"


class TestGateConformance(GovernanceConformance):
    plugin_class = Gate

    def make_limited(self, n: int):
        return Gate(n)


class TestCountsConformance(GovernanceConformance):
    plugin_class = Counts

    def make_limited(self, n: int):
        return Counts(n)


# how to make a registered plugin that holds a ceiling of n calls, when it takes one
CEILING_OF = {"budget": lambda cls: lambda n: cls(max_llm_calls=n, max_tool_calls=n)}


# Certify-all holds every registered plugin to the invariants without a ceiling; this holds the ones that take one to
# the invariants that need it (what certify-all does not run).
@pytest.mark.parametrize("name", sorted(CEILING_OF))
def test_a_registered_plugin_that_takes_a_ceiling_holds_it(name: str) -> None:
    cls = get_registry().resolve_by_type("governance", name).load_class()
    params = REGISTERED_PARAMS.get(name, {})
    rows = run_invariants(GovernanceSubject(lambda **kw: cls(**{**params, **kw}), name, CEILING_OF[name](cls)))
    assert [(i, v, d) for i, _, v, d in rows if v != "ok"] == []
