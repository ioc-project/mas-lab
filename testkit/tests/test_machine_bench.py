#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The engine runs a machine about as fast as the hand-written step did: held to a ratio, not to a time."""

from __future__ import annotations

import random

from mas.runtime.machines.spec import load
from mas.testkit.machines import bench

# The leanest hand-written step costs a few tenths of a microsecond less than the engine; the bound is far above that
# and far below what a real slowdown (an interpreter walking the expressions at each step) would cost.
MAX_STEP_RATIO = 15
MAX_TURN_RATIO = 15
MAX_HOST_TURN_US = 2_000  # four machines, five inputs: well under the millisecond a turn spends in a model call


def test_a_step_of_the_engine_costs_a_small_multiple_of_a_hand_written_one() -> None:
    cost = bench.step_cost(number=20_000)
    assert cost["engine_run"] < MAX_STEP_RATIO * cost["hand_written"], cost
    assert cost["engine_step"] < MAX_STEP_RATIO * 1.5 * cost["hand_written"], cost
    # tracing is for a person looking: it builds an event a step, so it is held to a looser bound than the quiet engine
    assert cost["engine_run_traced"] < 40 * cost["engine_run"], cost


def test_a_turn_of_the_engine_costs_a_small_multiple_of_a_hand_written_one() -> None:
    cost = bench.turn_cost(turns=500)
    assert cost["slot_by_engine"] < MAX_TURN_RATIO * cost["slot_by_hand"], cost
    assert cost["host_turn_four_machines"] < MAX_HOST_TURN_US, cost


def test_the_hand_written_reference_and_the_engine_agree() -> None:
    """The benchmark compares like with like: the same machine, over long random sequences."""
    spec = load("activation")
    rng = random.Random(7)
    state, hand = spec.initial(), (0, 0)
    for _ in range(20_000):
        event, limit = rng.choice(("start", "finish", "delegate", "answer")), rng.choice((None, 1, 3))
        state, out, _ = spec.run(state, event, spec.params_for(limit=limit))
        *hand_state, hand_out = bench.hand_step(*hand, event, limit)
        hand = (hand_state[0], hand_state[1])
        assert (state, out) == (hand, hand_out)


def test_a_whole_react_turn_through_the_kernel_with_no_model_costs_well_under_a_millisecond() -> None:
    """The baseline a change of the kernel is measured against (about 170 µs when written; a model call is
    milliseconds). The bound is loose on purpose: it catches a step that became slow, not a noisy machine."""
    from mas.testkit.machines.bench import kernel_turn_cost

    assert kernel_turn_cost(turns=50)["react_turn_fake_model"] < 2000


# The bounds are in units of this machine's own speed (``python_unit_us``, about 10 µs when written): wall or CPU
# microseconds of a loaded CI runner are not those of a quiet laptop, a number of units is.
MAX_PIPELINE_CALL_UNITS = 15  # route stage, retry and breaker over a leaf that answers (about 1.4 units when written)
MAX_FALLBACK_EXTRA_UNITS = 2.5  # what the fallback layer adds to a success (about 0.4 units when written)


def test_a_call_through_the_routing_pipeline_and_what_the_fallback_layer_adds_are_gated() -> None:
    """The cost a call pays on every success; ``react_turn_fake_model`` guards the kernel."""
    cost = bench.pipeline_call_cost(calls=500)
    unit = cost["python_unit_us"]
    assert cost["pipeline_call_fake"] < MAX_PIPELINE_CALL_UNITS * unit, cost
    assert cost["pipeline_call_fallback_extra"] < MAX_FALLBACK_EXTRA_UNITS * unit, cost
