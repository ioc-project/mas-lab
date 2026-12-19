#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``children`` and ``wallet`` machines are mutation-tested: a spawn ledger or a wallet door that breaks one rule of
its table turns the named invariant red, and the documents, the ports and the API vocabulary agree with both tables."""

from __future__ import annotations

import pytest
from kit_rows import one_row
from mas.runtime.machines.coupling import load_coupling
from mas.testkit import machines
from mas.testkit.contracts.machine import MachineSubject, run_invariants, subject_for
from mas.testkit.contracts.machine_drivers import ChildrenDriver, WalletDriver
from mas.testkit.machines import spec

HOST = load_coupling("host")


def verdict(name: str, driver: type, inv_id: str) -> str:
    return one_row(run_invariants(MachineSubject(machines.get(name), name, driver), [inv_id]))[2]


# ---- children ------------------------------------------------------------------------------------------------------


class Forgetful(ChildrenDriver):
    """A stop that gives the spawn back: the budget is a count of spawns, not of live children."""

    def apply(self, inp):
        out = super().apply(inp)
        if inp == "stop" and out == ("stopped", True):
            self.ctx.ledger._spawn_count["s"] -= 1
        return out


class NoCeiling(ChildrenDriver):
    """A ledger with no spawn ceiling: the spawn after the budget is accepted."""

    def __init__(self, bound: int = 3) -> None:
        super().__init__(bound)
        self.ctx.ledger.max_spawns = None


class StopsNothing(ChildrenDriver):
    """A stop that leaves the child registered."""

    def apply(self, inp):
        if inp == "stop" and self.ids:
            self.ids.pop()
            return "stopped", True
        return super().apply(inp)


class DeepIsAllowed(ChildrenDriver):
    """A depth ceiling that is not enforced."""

    def apply(self, inp):
        return super().apply("spawn" if inp == "spawn_deep" else inp)


class WrongStopAnswer(ChildrenDriver):
    def apply(self, inp):
        out, ok = super().apply(inp)
        return ("gone" if out == "stopped" else out), ok


class Mints(ChildrenDriver):
    """A stop of a child that is not alive that leaves a trace the table does not show."""

    def apply(self, inp):
        out = super().apply(inp)
        if inp == "stop" and out[0] == "unknown":
            self.ctx.ledger._sequence[("p", "extra")] = 1
        return out


CHILDREN = {
    "MC-01": [Forgetful, StopsNothing],
    "MC-02": [WrongStopAnswer],
    "MC-03": [NoCeiling, DeepIsAllowed],
    "MC-09": [Mints],
}


@pytest.mark.parametrize(("inv_id", "driver"), [(i, d) for i, ds in CHILDREN.items() for d in ds])
def test_a_ledger_that_breaks_a_rule_of_the_children_table_is_caught(inv_id: str, driver: type) -> None:
    assert verdict("children", driver, inv_id) == "fail"


def test_the_real_ledger_passes_the_children_invariants_that_the_mutants_break() -> None:
    for inv_id in CHILDREN:
        assert verdict("children", ChildrenDriver, inv_id) == "ok", inv_id


# ---- wallet --------------------------------------------------------------------------------------------------------


class RevokesNothing(WalletDriver):
    def apply(self, inp):
        if inp == "revoke":
            return "revoked", True
        return super().apply(inp)


class DelegatesFromRevoked(WalletDriver):
    """A delegation that goes ahead when the original identity is revoked."""

    def apply(self, inp):
        out = super().apply(inp)
        if inp == "delegate" and not out[1]:
            self.loop.run_until_complete(self.scheme.delegate({"identity": "w0"}))
            return "delegated", True
        return out


class SignsUndeclared(WalletDriver):
    """A door that lets an operation the scheme never declared through."""

    def apply(self, inp):
        return ("signed", True) if inp == "sign" else super().apply(inp)


class RevokeAnswers(WalletDriver):
    def apply(self, inp):
        out, ok = super().apply(inp)
        return ("done" if out == "revoked" else out), ok


class KeepsACache(WalletDriver):
    """A door that keeps something once an identity was revoked, which the table does not show."""

    def apply(self, inp):
        out = super().apply(inp)
        if inp == "revoke":
            self.caller._cache[("x", len(self.caller._cache))] = object()
        return out


WALLET = {
    "MC-01": [RevokesNothing],
    "MC-02": [RevokeAnswers],
    "MC-03": [DelegatesFromRevoked, SignsUndeclared],
    "MC-09": [KeepsACache],
}


@pytest.mark.parametrize(("inv_id", "driver"), [(i, d) for i, ds in WALLET.items() for d in ds])
def test_a_wallet_that_breaks_a_rule_of_the_wallet_table_is_caught(inv_id: str, driver: type) -> None:
    assert verdict("wallet", driver, inv_id) == "fail"


def test_the_real_door_passes_the_wallet_invariants_that_the_mutants_break() -> None:
    for inv_id in WALLET:
        assert verdict("wallet", WalletDriver, inv_id) == "ok", inv_id


# ---- the documents, the ports and the API vocabulary ----------------------------------------------------------------


def test_the_rows_of_plugin_apis_are_read_and_cited_by_the_two_tables() -> None:
    rows = {r for r in spec.rows() if r.startswith("plugin-apis#")}
    assert len(rows) == 13
    cited = spec.cited([machines.get("children"), machines.get("wallet")])
    assert set(cited) == rows


def test_the_two_tables_agree_with_the_documents_and_the_ports() -> None:
    tables = {n: machines.get(n) for n in machines.NAMES}
    assert spec.problems(list(tables.values())) == []
    assert HOST.problems(tables) == []
    assert HOST.api_problems(tables) == []


def test_a_row_of_plugin_apis_that_no_table_cites_is_reported() -> None:
    tables = [machines.get(n) for n in machines.NAMES if n != "wallet"]
    assert any(p.startswith("plugin-apis#delegate-a-live-identity") for p in spec.problems(tables))


def test_an_api_that_drives_an_input_the_table_lacks_is_reported() -> None:
    wallet = machines.get("wallet")
    from dataclasses import replace

    cut = replace(
        wallet,
        inputs=tuple(i for i in wallet.inputs if i.name != "revoke"),
        rules=tuple(r for r in wallet.rules if r.input != "revoke"),
    )
    assert any("wallet.revoke" in p for p in HOST.api_problems({"wallet": cut}))


def test_the_subjects_are_the_ones_the_machine_kit_builds() -> None:
    for name, driver in (("children", ChildrenDriver), ("wallet", WalletDriver)):
        subject = subject_for(type, name, {})
        assert subject.machine.name == name
        assert subject.make is driver
