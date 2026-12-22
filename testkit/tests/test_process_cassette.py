# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The process cassette: the edge of the driver written down and replayed with no executor, the same on any hash seed;
the state of tables as a value that reads back; the benches of the host, the stack and the session."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from mas.library.standard.lib.stack import machines as stack_machines
from mas.runtime.driver import driver as kernel_driver
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.driver.tables import Driven
from mas.runtime.machines import spec, wire
from mas.testkit.machines import bench
from mas.testkit.machines.process_cassette import CassetteMismatch, Tape, left_over, recording, replaying


class Layers:
    def __init__(self) -> None:
        self.log: list[str] = []

    def start_layers(self) -> None:
        self.log.append("start")

    def stop_layers(self) -> None:
        self.log.append("stop")


def _feed(table):
    """A stack that starts, starts again and stops, over ``table``."""
    life, layers, state, outs = Driven(stack_machines.LIFECYCLE, table), Layers(), ("no", "no"), []
    for event in ("start", "start", "stop", "stop"):
        state, said, _ = life.run(state, event, layers)
        outs.append(said)
    return state, outs, layers.log


def test_a_feed_replays_from_its_tape_with_no_executor_and_the_same_stream():
    live, tape = recording(stack_machines.TABLE)
    state, outs, log = _feed(live)
    assert log == ["start", "stop"] and outs[0] == ["run", "started"]
    assert [line["executor"] for line in tape.lines] == ["E-STACK", "E-STACK"]
    assert tape.lines[0] == {
        "answers": [{"Said": "started_ok"}],
        "commands": [{"Do": "stack.start_layers"}],
        "executor": "E-STACK",
    }
    replayed = replaying(stack_machines.TABLE, Tape.loads(tape.dumps()))
    assert _feed(replayed)[:2] == (state, outs)  # the layers were not touched: the tape answered
    assert left_over(replayed) == 0


def test_a_feed_that_asks_for_something_else_than_the_tape_is_refused():
    live, tape = recording(stack_machines.TABLE)
    _feed(live)
    wrong = replaying(stack_machines.TABLE, tape)
    life = Driven(stack_machines.LIFECYCLE, wrong)
    with pytest.raises(CassetteMismatch, match="the tape has"):
        life.run(("yes", "no"), "stop", Layers())  # the tape holds a start first


def test_the_tape_has_canonical_bytes_and_a_digest():
    live, tape = recording(stack_machines.TABLE)
    _feed(live)
    again, other = recording(stack_machines.TABLE)
    _feed(again)
    assert tape.dumps() == other.dumps() and tape.digest() == other.digest()
    assert tape.dumps().endswith(b"\n") and b" " not in tape.dumps().replace(b"E-STACK", b"")


def _turn(table):
    """One user turn of a kernel with the simulated engine, its executors taken from ``table``."""
    kernel_driver.TABLE, saved = table, kernel_driver.TABLE
    try:
        inst = RuntimeInstance.from_parts(engine=SimulatedEngine())
        trace = inst.run_user_text("hi")
    finally:
        kernel_driver.TABLE = saved
    return [e.code for e in trace.boundary_errors], [wire.digest(wire_step(s)) for s in trace.steps]


def wire_step(step) -> dict:
    from mas.testkit.machines.process_cassette import wire_form

    return {"in": wire_form(step.ingress), "out": [wire_form(c) for c in step.egress]}


def test_a_kernel_turn_replays_from_the_commands_and_answers_it_made():
    from mas.runtime.driver.executors import TABLE

    live, tape = recording(TABLE)
    said, steps = _turn(live)
    assert said == ["MISSING_TOOL_NAME"] and tape.lines  # the simulated engine's tool call has no name: an error turn
    assert any(c["kind"] == "RAISE_BOUNDARY_ERROR" for line in tape.lines for c in line["commands"])
    replayed = replaying(TABLE, tape)
    # the machine gives the same stream; what an executor writes (the error to the caller) is not replayed
    assert _turn(replayed)[1] == steps
    assert left_over(replayed) == 0


# ---- the same stream on any hash seed -----------------------------------------------------------------------------

SCRIPT = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, {tests!r})
    from test_process_cassette import _feed, _turn
    from mas.runtime.driver.executors import TABLE
    from mas.library.standard.lib.stack import machines as stack_machines
    from mas.runtime.machines import spec, wire
    from mas.testkit.machines.process_cassette import recording
    from mas.runtime.reliability.tables import Run

    live, tape = recording(stack_machines.TABLE)
    _feed(live)
    kernel, ktape = recording(TABLE)
    said, steps = _turn(kernel)
    machines = {{n: spec.machine_named(n) for n in (*spec.NAMES, *spec.shipped())}}
    states = {{n: [wire.digest(m.encode(m.initial()))] for n, m in machines.items()}}
    run = Run("retry", attempts=3)
    run.fire("start"); run.fire("retryable_fail"); run.fire("tick")
    print(tape.digest(), wire.digest(states), wire.digest(list(run.state)), said, wire.digest(steps))
    """
)


def test_the_stream_the_states_and_the_hashes_are_the_same_on_every_hash_seed():
    tests = str(Path(__file__).parent)
    code = SCRIPT.format(tests=tests)
    seen = set()
    for seed in ("0", "1", "4242", "random"):
        done = subprocess.run(
            [sys.executable, "-c", code],
            env={"PYTHONHASHSEED": seed, "PYTHONPATH": ":".join(sys.path), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr[-2000:]
        seen.add(done.stdout.strip())
    assert len(seen) == 1, seen


# ---- the state of the world is a value that reads back ----------------------------------------------------------


@pytest.mark.parametrize("name", [*spec.NAMES, *spec.shipped()])
def test_the_states_of_a_table_round_trip_through_the_wire(name):
    machine = spec.machine_named(name).bounded(2)
    graph = machine.reachable()
    for state in graph.states[:400]:
        data = machine.encode(state)
        assert machine.decode(json.loads(wire.dumps(data))) == state
        assert wire.dumps(machine.encode(machine.decode(data))) == wire.dumps(data)


def test_the_world_of_a_run_round_trips_and_reads_back_as_the_same_bytes():
    inst = RuntimeInstance.from_parts(engine=SimulatedEngine())
    inst.run_user_text("hi")
    first = wire.dumps(inst.snapshot())
    other = RuntimeInstance.from_parts(engine=SimulatedEngine())
    other.load_checkpoint(json.loads(first))
    assert wire.dumps(other.snapshot()) == first


# ---- the benches ---------------------------------------------------------------------------------------------------


def test_the_benches_of_the_host_the_stack_and_the_session_report_a_number():
    cost = {**bench.host_turn_cost(200), **bench.stack_send_cost(500), **bench.session_op_cost(2_000)}
    assert set(cost) == {
        "host_turn_put",
        "stack_send",
        "session_status_step",
        "session_delta_verdict",
        "session_steer_route",
    }
    assert 0 < cost["session_status_step"] < cost["host_turn_put"] < 5_000, cost
    assert 0 < cost["stack_send"] < 500, cost
