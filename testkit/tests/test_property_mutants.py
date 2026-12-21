#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A property carried by a table of the kernel has a mutant of the kernel that its invariants must turn red.

``mas_properties.yaml`` names, for each property of a whole machine, the mutant (``mutant:``) that breaks it. Here each
mutant is a change to the real kernel code that makes the property false, made only through the seam
(``mas.testkit.machines.seam``: the step of the activation slot and the step of the lifecycle), never by reaching into
the kernel's own objects, so a kernel that runs its tables another way changes the seam alone. The invariants the
property needs of ``machine_conformance`` must fail on it and hold on the real code. A property of a table with
no mutant here, or a mutant no property names, fails."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager

import pytest
from kit_rows import one_row
from mas.testkit import catalog
from mas.testkit.contracts.machine import load_target, run_invariants, subject_for
from mas.testkit.machines import seam


def _finish_never_ends_the_turn():
    """The end of a turn is acknowledged and the turn stays open."""
    return seam.slot_step(
        lambda real: (
            lambda slot, event, limit=None: seam.slot_count() if event == "finish" else real(slot, event, limit)
        )
    )


def _end_of_turn_forgets_the_queue():
    """The turn ends but the slot never says to serve what waits."""

    def wrap(real):
        def step(slot, event, limit=None):
            out = real(slot, event, limit)
            return seam.slot_count() if out == seam.slot_drain() else out

        return step

    return seam.slot_step(wrap)


def _pause_is_ignored():
    """The kernel is told to pause and keeps running."""
    return seam.lifecycle_step(lambda real: lambda *key: seam.no_move(key) if seam.is_pause(key) else real(*key))


def _abort_is_ignored():
    """The kernel is told to abort and keeps running: the run cannot be stopped."""
    return seam.lifecycle_step(lambda real: lambda *key: seam.no_move(key) if seam.is_abort(key) else real(*key))


def _stopped_run_resumes():
    """An abort only pauses the run, so a resume takes it up again: a stop is not final."""
    return seam.lifecycle_step(lambda real: lambda *key: real("pause", *key[1:]) if seam.is_abort(key) else real(*key))


#: mutant -> (the machine it is driven on, the invariant that compares the code with the table and must catch it
#: (MC-01: the state after each input; MC-02: the output), how the kernel is changed)
MUTANTS: dict[str, tuple[str, str, Callable[[], AbstractContextManager[None]]]] = {
    "finish_never_ends_the_turn": ("activation", "MC-01", _finish_never_ends_the_turn),
    "end_of_turn_forgets_the_queue": ("activation", "MC-02", _end_of_turn_forgets_the_queue),
    "pause_is_ignored": ("dp_batch", "MC-01", _pause_is_ignored),
    "abort_is_ignored": ("dp_batch", "MC-01", _abort_is_ignored),
    "stopped_run_resumes": ("dp_batch", "MC-01", _stopped_run_resumes),
}


def _verdict(name: str, invariant: str) -> str:
    cls, name = load_target(name)
    return one_row(run_invariants(subject_for(cls, name, {"depth": 3}), [invariant]))[2]


def _machine_properties() -> dict[str, dict]:
    return {p: v for p, v in catalog.mas_properties().items() if v["level"] == "machine"}


def test_every_property_of_a_table_has_its_mutant_and_every_mutant_its_property() -> None:
    assert {v["mutant"] for v in _machine_properties().values()} == set(MUTANTS)


@pytest.mark.parametrize("prop", sorted(_machine_properties()))
def test_the_mutant_of_a_property_turns_its_invariant_red_and_the_real_kernel_passes(prop) -> None:
    info = catalog.mas_properties()[prop]
    needed = next(n for n in info["needs"] if n["kind"] == "machine_conformance")["invariants"]
    machine, invariant, mutate = MUTANTS[info["mutant"]]
    assert invariant in needed  # the property names the invariant that catches its mutant
    assert _verdict(machine, invariant) == "ok"
    with mutate():
        assert _verdict(machine, invariant) == "fail"
    assert _verdict(machine, invariant) == "ok"  # the seam puts the real kernel back
