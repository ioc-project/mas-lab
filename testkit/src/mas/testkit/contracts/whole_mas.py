#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The whole-MAS kit: WM-1 to WM-5, on a reference team and one mutant of it for each check.

Each invariant runs the check it names on a team that keeps the property (the reference: a planner that hands a slice
of its budget and announces a stage to a researcher, over an ordered link) and on a mutant that breaks exactly that
property. It holds when the check calls the reference ``proven`` or ``bounded`` and the mutant ``violated``, so a check
that says yes to everything turns its invariant red. ``WM-5`` is the rule that a check that cannot run is not a
success: a team that names an agent nobody gave is ``unproven`` for every check.

The checks are in :mod:`mas.testkit.whole_mas`; ``mas-ctl verify --mas --run`` runs this kit next to them.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from mas.runtime.machines.spec import Machine, loads
from mas.testkit import whole_mas
from mas.testkit.contracts.base import make_registry, run_all
from mas.testkit.whole_mas import BOUNDED, PROVEN, UNPROVEN, VIOLATED, Team

INVARIANTS, invariant = make_registry()

TABLES = Path(__file__).resolve().parents[1] / "reference" / "tables"
LINK = {"link": "local", "ordered": True}


def table(name: str, edit: Callable[[str], str] = lambda text: text) -> Machine:
    """A table of the reference team, its text changed by ``edit`` (a mutant: see :func:`swap`)."""
    return loads(edit((TABLES / f"{name}.machine.yaml").read_text(encoding="utf-8")))


def swap(old: str, new: str) -> Callable[[str], str]:
    def edit(text: str) -> str:
        assert old in text, f"the reference table has no {old!r}: the mutant no longer applies"
        return text.replace(old, new)

    return edit


def reference(
    *,
    budget: Machine | None = None,
    phase: Machine | None = None,
    waits: dict[str, set[str]] | None = None,
    edges: dict[tuple[str, str], dict[str, Any]] | None = None,
    extra: dict[str, list[Machine]] | None = None,
) -> Team:
    """The planner hands a slice and announces a stage to the researcher. Each knob is what a mutant changes."""
    budget = budget or table("budget")
    phase = phase or table("phase")
    tables = {"planner": [budget, phase], "researcher": [budget, phase], **(extra or {})}
    return Team(
        tables,
        waits if waits is not None else {"planner": {"researcher"}},
        edges if edges is not None else {("planner", "researcher"): LINK},
        frozenset(tables),
    )


def _slice_is_not_what_it_held() -> Team:
    # the slice that travels is one less than the table took out of what it held
    return reference(budget=table("budget", swap('sent: "slice_size"}', 'sent: "slice_size - 1"}')))


def _a_grant_is_refused() -> Team:
    # a table that turns a grant down while the sender has already given it up: it is lost in flight
    takes = 'set: {held: "held + slice", received: "received + slice"}, out: "\'received\'"}\n'
    return reference(
        budget=table(
            "budget",
            swap(
                f'  - {{input: "granted", {takes}',
                f'  - {{input: "granted", guard: "held == 0", {takes}'
                '  - {input: "granted", guard: "held > 0", out: "\'full\'", accepted: false}\n',
            ),
        )
    )


def _two_senders_race_for_a_stage() -> Team:
    edges = {("planner", "researcher"): LINK, ("reviewer", "researcher"): LINK}
    return reference(edges=edges, extra={"reviewer": [table("phase")]})


def _a_ring_of_waiting_agents() -> Team:
    edges = {("planner", "researcher"): LINK, ("researcher", "planner"): LINK}
    return reference(waits={"planner": {"researcher"}, "researcher": {"planner"}}, edges=edges)


#: The team that breaks each property and nothing else the reference has.
MUTANTS: dict[str, Callable[[], Team]] = {
    "WM-1": _slice_is_not_what_it_held,
    "WM-2": _a_grant_is_refused,
    "WM-3": _two_senders_race_for_a_stage,
    "WM-4": _a_ring_of_waiting_agents,
}


class ReferenceSubject:
    """The checks the kit ships."""

    @staticmethod
    def check(inv_id: str, team: Team) -> dict[str, Any]:
        return whole_mas.CHECKS[inv_id](team)


def _catches(subject: Any, inv_id: str) -> None:
    kept = subject.check(inv_id, reference())
    assert kept["state"] in (PROVEN, BOUNDED), f"{inv_id}: the reference team is {kept['state']}: {kept['why']}"
    broken = subject.check(inv_id, MUTANTS[inv_id]())
    assert broken["state"] == VIOLATED, f"{inv_id}: the mutant team is {broken['state']}, not violated: {broken['why']}"


@invariant(
    "WM-1",
    "What a table hands on with a message is exactly what it no longer holds, and what the receiving table takes is "
    "exactly what the message carried.",
)
def delegated_budget_conserved(subject: Any) -> None:
    _catches(subject, "WM-1")


@invariant(
    "WM-2",
    "The team's total is what the host funded: no grant is lost when a table refuses it, only a send or a receipt "
    "moves the hand-on and received accounts, and every number sent has a table that takes it.",
)
def team_tokens_conserved(subject: Any) -> None:
    _catches(subject, "WM-2")


@invariant(
    "WM-3",
    "A table whose result depends on the order of two carried messages has one sender over an ordered link, or a "
    "sender that waits for each answer; two senders to it are a race.",
)
def cross_agent_order(subject: Any) -> None:
    _catches(subject, "WM-3")
    waiting = reference(
        edges={("planner", "researcher"): {"link": "udp", "ordered": False}}, waits={"planner": {"researcher"}}
    )
    assert subject.check("WM-3", waiting)["state"] != VIOLATED, "a sender that waits for each answer is in order"
    loose = reference(edges={("planner", "researcher"): {"link": "udp", "ordered": False}}, waits={})
    assert subject.check("WM-3", loose)["state"] == VIOLATED, "an unordered link to an order-sensitive table is a race"


@invariant(
    "WM-4",
    "No ring of agents each waiting on the next for an answer, and no ring of agents that each need a grant from the "
    "next before their tables let them send.",
)
def no_team_deadlock(subject: Any) -> None:
    _catches(subject, "WM-4")
    unfunded = table(
        "budget", swap('fund: {where: "held + total <= bound and funded + total <= bound"', 'fund: {where: "False"')
    )
    starved = reference(
        budget=unfunded, waits={}, edges={("planner", "researcher"): LINK, ("researcher", "planner"): LINK}
    )
    got = subject.check("WM-4", starved)
    assert got["state"] == VIOLATED and "grant" in got["why"], f"a ring of unfunded agents is not seen: {got['why']}"


@invariant(
    "WM-5",
    "A check that cannot run is not a success: a team that names an agent nobody gave is unproven by every check, "
    "never proven and never skipped.",
)
def cannot_run_is_not_a_pass(subject: Any) -> None:
    team = reference(edges={("planner", "researcher"): LINK, ("planner", "ghost"): LINK})
    for inv_id in MUTANTS:
        got = subject.check(inv_id, team)
        assert got["state"] == UNPROVEN, f"{inv_id}: an agent that was not given leaves the check {got['state']}"


def run_invariants(subject: Any = None, only: list[str] | None = None):
    """``(id, statement, verdict, detail)`` for each invariant, on the kit's own checks unless a subject is given."""
    return run_all(INVARIANTS, subject or ReferenceSubject(), only)
