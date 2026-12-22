#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The policy_compiler kit is mutation-tested: each broken compiler turns its named invariant red; the real one passes.

The mutants are the real compiler with one rule of the policy broken in what it writes: a slice dropped, a delegation
reversed, a step run out of order, an approval lost, a ring of waiting agents, a peer nobody allowed."""

from __future__ import annotations

import copy
import hashlib
import itertools
import os
from collections.abc import Callable
from typing import Any

import pytest
import yaml
from mas.library.standard.plugins.policy_compile.team import TeamPolicyCompiler
from mas.testkit.contracts.policy_compiler import (
    INVARIANTS,
    PolicyCompilerConformance,
    PolicyCompilerSubject,
    run_invariants,
)

Files = dict[str, str]


def _refreshed(files: Files) -> Files:
    """``team.yaml`` with the digests of the files as they are now: a mutant is a compiler that is consistent."""
    summary = yaml.safe_load(files["team.yaml"])
    summary["files"] = {p: hashlib.sha256(t.encode()).hexdigest() for p, t in sorted(files.items()) if p != "team.yaml"}
    return {**files, "team.yaml": yaml.safe_dump(summary, sort_keys=False)}


def _edit(suffix: str, fn: Callable[[dict[str, Any]], bool]) -> Callable[[Files], Files]:
    """Edit the first file ending in ``suffix`` that ``fn`` applies to (``fn`` changes the mapping and says yes)."""

    def edit(files: Files) -> Files:
        for path in sorted(p for p in files if p.endswith(suffix)):
            data = yaml.safe_load(files[path])
            if fn(data):
                return _refreshed({**files, path: yaml.safe_dump(data, sort_keys=False, width=10_000)})
        return files

    return edit


def _rules(table: dict, inp: str) -> list[dict]:
    return [r for r in table["rules"] if r["input"] == inp]


def _mutant(edit: Callable[[Files], Files], name: str) -> type:
    class Mutant(TeamPolicyCompiler):
        def compile(self, document):
            return edit(super().compile(document))

    Mutant.__name__ = name
    return Mutant


def _drop_a_slice(policy: dict) -> bool:
    slices = (policy.get("budget") or {}).get("slices")
    if slices:
        del slices[sorted(slices)[0]]
    return bool(slices)


def _a_peer_nobody_allowed(policy: dict) -> bool:
    policy["communication"]["peers"].append("stranger")
    return True


def _wait_on_the_sender(policy: dict) -> bool:
    """The agent that only informs is made to wait (the default send API): a ring of waits with its peer."""
    return bool(policy["communication"].pop("send_api", None))


def _drop_the_receiving_carry(table: dict) -> bool:
    carry = (table.get("carries") or {}).get("slice") or {}
    if carry.get("on_receive") and not carry.get("on_send"):
        del table["carries"]
        return True
    return False


def _shorten_a_slice(table: dict) -> bool:
    rule = next(iter(_rules(table, "delegate")), None)
    if rule:
        rule["set"]["sent"] = "slice_size - 1"
    return bool(rule)


def _refuse_a_grant(table: dict) -> bool:
    (rule,) = _rules(table, "granted") or (None,)
    if rule is None:
        return False
    table["rules"].remove(rule)
    table["rules"] += [
        {**rule, "guard": "held == 0"},
        {"input": "granted", "guard": "held > 0", "out": "'full'", "accepted": False},
    ]
    return True


def _run_out_of_order(table: dict) -> bool:
    rules = _rules(table, "begin_review")
    if not rules:
        return False
    rules[0]["guard"], rules[1]["guard"] = "review == 'pending'", "review != 'pending'"
    return True


def _never_announce(table: dict) -> bool:
    rules = _rules(table, "announce")
    if not rules:
        return False
    rules[0]["accepted"] = False
    return True


def _lose_an_approval(table: dict) -> bool:
    rule = next(iter(_rules(table, "finish_sign_off")), None)
    if rule is None:
        return False
    rule["set"], rule["out"] = {"sign_off": "'done'"}, "'approved'"
    return True


def _no_properties(table: dict) -> bool:
    return table.pop("properties", None) is not None


def _no_sentence(table: dict) -> bool:
    for prop in table["properties"].values():
        if prop.get("doc"):
            prop["doc"] = "waits."
            return True
    return False


_counter = itertools.count()


class Good(TeamPolicyCompiler):
    pass


class NoFormat(Good):
    FORMAT = ""


class NoExamples(Good):
    EXAMPLES: list = []


class NoUnsupported(Good):
    UNSUPPORTED: list = []


def _break_a_table(files: Files) -> Files:
    path = next(p for p in sorted(files) if p.endswith("workflow.machine.yaml"))
    return _refreshed({**files, path: files[path].replace("rules:", "rulez:", 1)})


def _write_outside(files: Files) -> Files:
    return {**files, "../escape.machine.yaml": files["team.yaml"]}


def _forget_a_file(files: Files) -> Files:
    path = sorted(p for p in files if p.endswith("policy.yaml"))[-1]
    return {p: t for p, t in files.items() if p != path}


def _stale_digest(files: Files) -> Files:
    path = sorted(p for p in files if p.endswith("policy.yaml"))[0]
    return {**files, path: files[path] + "# edited\n"}


NotATable = _mutant(_break_a_table, "NotATable")
WritesOutside = _mutant(_write_outside, "WritesOutside")
ForgetsAFile = _mutant(_forget_a_file, "ForgetsAFile")
StaleDigest = _mutant(_stale_digest, "StaleDigest")
NoProperties = _mutant(_edit("workflow.machine.yaml", _no_properties), "NoProperties")
NoSentence = _mutant(_edit("workflow.machine.yaml", _no_sentence), "NoSentence")
# the approval is lost: finishing the step is enough, and the property that says so no longer holds
LosesAnApproval = _mutant(_edit("workflow.machine.yaml", _lose_an_approval), "LosesAnApproval")
DropsASlice = _mutant(_edit("policy.yaml", _drop_a_slice), "DropsASlice")
# a receiving table that no longer takes the slice it is sent (it carries nothing)
DropsTheReceivingSlice = _mutant(_edit("budget.machine.yaml", _drop_the_receiving_carry), "DropsTheReceivingSlice")
# the slice that travels is one less than what the table gave up
ShortensASlice = _mutant(_edit("budget.machine.yaml", _shorten_a_slice), "ShortensASlice")
LosesAGrant = _mutant(_edit("budget.machine.yaml", _refuse_a_grant), "LosesAGrant")
CreatesARing = _mutant(_edit("policy.yaml", _wait_on_the_sender), "CreatesARing")
AddsAPeer = _mutant(_edit("policy.yaml", _a_peer_nobody_allowed), "AddsAPeer")
# a step that follows another begins without waiting for it
RunsOutOfOrder = _mutant(_edit("workflow.machine.yaml", _run_out_of_order), "RunsOutOfOrder")
NoAnnouncement = _mutant(_edit("workflow.machine.yaml", _never_announce), "NoAnnouncement")


def _reverse_a_delegation(files: Files) -> Files:
    """The first delegation is written the other way round: the sender no longer lists the receiver, which lists it."""
    loaded = {p: yaml.safe_load(t) for p, t in files.items() if p.endswith("policy.yaml")}
    sender = next(d for _, d in sorted(loaded.items()) if (d.get("budget") or {}).get("slices"))
    peer = sorted(sender["budget"]["slices"])[0]
    sender["communication"]["peers"].remove(peer)
    receiver = next(d for d in loaded.values() if d["agent"] == peer)
    receiver["communication"]["peers"] = sorted([*receiver["communication"]["peers"], sender["agent"]])
    return _refreshed({**files, **{p: yaml.safe_dump(d, sort_keys=False) for p, d in loaded.items()}})


def _wrong_role(policy: dict) -> bool:
    approvals = policy.get("approvals")
    if approvals:
        approvals[sorted(approvals)[0]] = "clerk"
    return bool(approvals)


ReversesADelegation = _mutant(_reverse_a_delegation, "ReversesADelegation")
WrongRole = _mutant(_edit("policy.yaml", _wrong_role), "WrongRole")


class IgnoresUnknown(Good):
    def compile(self, document):
        return super().compile({k: v for k, v in document.items() if k != "__nope__"})


class DoesNotNameIt(Good):
    def compile(self, document):
        try:
            return super().compile(document)
        except ValueError:
            raise ValueError("the document is not valid") from None


class AcceptsEmpty(Good):
    def compile(self, document):
        return super().compile(self.EXAMPLES[0]["document"]) if not document else super().compile(document)


class Moving(Good):
    def compile(self, document):
        out = super().compile(document)
        return {**out, "team.yaml": out["team.yaml"] + f"# call {next(_counter)}\n"}


class OrderOfKeys(Good):
    """Writes the agents in the order the document lists them: the order of the keys changes the files."""

    def compile(self, document):
        out = super().compile(document)
        return {**out, "team.yaml": out["team.yaml"] + f"# {list(document['agents'])}\n"}


class EditsDocument(Good):
    def compile(self, document):
        out = super().compile(document)
        document["seen"] = True
        return out


class ReadsEnv(Good):
    def compile(self, document):
        out = super().compile(document)
        return {**out, "team.yaml": out["team.yaml"] + f"# {os.environ.get('MUTANT', '')}\n"}


class WritesFile(Good):
    def compile(self, document):
        with open("compiled.yaml", "w", encoding="utf-8") as handle:
            handle.write("x")
        return super().compile(document)


@pytest.fixture(autouse=True)
def _folder(tmp_path, monkeypatch) -> None:
    """A mutant that writes a file writes it here, not in the checkout."""
    monkeypatch.chdir(tmp_path)


def verdicts(cls: type) -> dict[str, str]:
    return {r[0]: r[2] for r in run_invariants(PolicyCompilerSubject(cls, cls.__name__))}


#: Each broken compiler and the invariants that must turn red for it (it may break others too).
MUTANTS: list[tuple[type, set[str]]] = [
    (NoFormat, {"PC-01"}),
    (NoExamples, {"PC-01"}),
    (NoUnsupported, {"PC-01"}),
    (NotATable, {"PC-02"}),
    (WritesOutside, {"PC-02"}),
    (ForgetsAFile, {"PC-02", "PC-05"}),
    (StaleDigest, {"PC-02"}),
    (NoProperties, {"PC-03"}),
    (NoSentence, {"PC-03"}),
    (DropsASlice, {"PC-06"}),
    (DropsTheReceivingSlice, {"PC-04", "PC-06"}),
    (ShortensASlice, {"PC-04", "PC-06"}),
    (LosesAGrant, {"PC-04"}),
    (ReversesADelegation, {"PC-05"}),
    (CreatesARing, {"PC-04", "PC-05"}),
    (AddsAPeer, {"PC-05"}),
    (RunsOutOfOrder, {"PC-03", "PC-07"}),
    (NoAnnouncement, {"PC-07"}),
    (LosesAnApproval, {"PC-03", "PC-08"}),
    (WrongRole, {"PC-08"}),
    (IgnoresUnknown, {"PC-09"}),
    (DoesNotNameIt, {"PC-09"}),
    (AcceptsEmpty, {"PC-09"}),
    (Moving, {"PC-10"}),
    (OrderOfKeys, {"PC-10"}),
    (EditsDocument, {"PC-10"}),
    (ReadsEnv, {"PC-10"}),
    (WritesFile, {"PC-10"}),
]


def test_good_is_correct() -> None:
    assert verdicts(Good) == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "red"), MUTANTS, ids=[c.__name__ for c, _ in MUTANTS])
def test_mutant_is_caught(cls: type, red: set[str]) -> None:
    got = verdicts(cls)
    assert {i for i in red if got[i] != "fail"} == set(), got


#: The mutants that change the files themselves (the others differ in what they refuse, read or write).
FILE_MUTANTS = [
    NotATable, WritesOutside, ForgetsAFile, StaleDigest, NoProperties, NoSentence, DropsASlice, DropsTheReceivingSlice,
    ShortensASlice, LosesAGrant, ReversesADelegation, CreatesARing, AddsAPeer, RunsOutOfOrder, NoAnnouncement,
    LosesAnApproval, WrongRole,
]  # fmt: skip


@pytest.mark.parametrize("cls", FILE_MUTANTS, ids=lambda c: c.__name__)
def test_a_mutant_that_writes_files_changes_them(cls: type) -> None:
    """A mutant that edits nothing proves nothing: some example must compile to other files than the real compiler's."""
    docs = [ex["document"] for ex in TeamPolicyCompiler.EXAMPLES]
    assert any(cls().compile(copy.deepcopy(d)) != TeamPolicyCompiler().compile(copy.deepcopy(d)) for d in docs)


def test_every_invariant_has_a_mutant() -> None:
    assert set().union(*(red for _, red in MUTANTS)) == set(INVARIANTS)


class TestTeamConformance(PolicyCompilerConformance):
    plugin_class = TeamPolicyCompiler
