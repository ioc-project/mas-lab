# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The stack runs its layers as the machine ``stack_lifecycle`` says: once to start, once to stop."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.stack import Layer, Stack, machines
from mas.runtime.driver.tables import Driven
from mas.runtime.machines import spec


class _Bottom(Layer):
    needs_lower = False

    def __init__(self, tag: str, log: list[str], fail_start: bool = False) -> None:
        super().__init__()
        self.tag, self.log, self.fail_start = tag, log, fail_start

    def start(self) -> None:
        self.log.append(f"start:{self.tag}")
        if self.fail_start:
            raise RuntimeError(f"start {self.tag}")

    def stop(self) -> None:
        self.log.append(f"stop:{self.tag}")


class _Top(_Bottom):
    needs_lower = True


def test_the_machine_keeps_its_claims():
    assert spec.check_properties(machines.LIFECYCLE) == []


def test_start_and_stop_run_the_layers_once_bottom_first_then_top_first():
    log: list[str] = []
    stack = Stack([_Bottom("a", log), _Top("b", log)])
    stack.start()
    stack.start()
    stack.stop()
    stack.stop()
    assert log == ["start:a", "start:b", "stop:b", "stop:a"]


def test_a_failed_start_unwinds_the_stack_once_and_raises_the_start_error():
    log: list[str] = []
    stack = Stack([_Bottom("a", log), _Top("b", log, fail_start=True)])
    with pytest.raises(RuntimeError, match="start b"):
        stack.start()
    assert log == ["start:a", "start:b", "stop:b", "stop:a"]
    stack.stop()  # already stopped by the unwind
    assert log == ["start:a", "start:b", "stop:b", "stop:a"]


class _Layers:
    """What E-STACK calls for a stack of three layers."""

    def __init__(self, fail_at: int | None = None) -> None:
        self.log: list[str] = []
        self.fail_at = fail_at

    def start_layers(self) -> None:
        for n in range(3):
            self.log.append(f"start{n}")
            if n == self.fail_at:
                raise RuntimeError(f"start {n}")

    def stop_layers(self) -> None:
        self.log.append("stop")


def _life() -> Driven:
    return Driven(machines.LIFECYCLE, machines.TABLE)


def test_the_table_is_served_by_e_stack_and_says_how_a_start_ended_in_its_file():
    assert {ex.name for ex in machines.TABLE.values()} == {"E-STACK"}
    assert set(machines.TABLE) == {"Do.stack.start_layers", "Do.stack.stop_layers"}
    assert dict(machines.LIFECYCLE.on_return) == {"stack.start_layers": "started_ok"}
    assert dict(machines.LIFECYCLE.on_raise) == {"stack.start_layers": "start_failed"}


def test_a_driven_run_gives_what_machine_run_gives_and_runs_the_commands():
    life, layers = _life(), _Layers()
    state, outs, accepted = life.run(("no", "no"), "start", layers)
    assert (state, outs, accepted) == (("yes", "no"), ["run", "started"], True)
    assert layers.log == ["start0", "start1", "start2"]
    assert life.fire(state, "start", layers) == (state, "noop", True)  # a table that says noop asks for nothing
    state, outs, _ = life.run(state, "stop", layers)
    assert (state, outs, layers.log[-1]) == (("yes", "yes"), ["run"], "stop")


def test_a_layer_that_raises_is_start_failed_for_the_table_and_the_error_is_raised_at_the_end():
    kept: list[tuple] = []
    life, layers = _life(), _Layers(fail_at=1)
    with pytest.raises(RuntimeError, match="start 1"):
        life.run(("no", "no"), "start", layers, keep=kept.append)
    assert layers.log == ["start0", "start1", "stop"]  # start_failed asks to stop the layers (the unwind)
    assert kept and kept[0][0] == "no"
