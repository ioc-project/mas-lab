#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The checkpoint layout has a version: format 2 adds the state of the policy tables; format 1 is still read."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.runtime.kernel.orchestrator import CHECKPOINT_FORMAT, RuntimeKernel
from mas.runtime.kernel.state_serialize import CheckpointVersionError
from mas.runtime.machines import policy, spec
from mas.runtime.schema.ingress import CtxAssemblyComplete, UserInputReceived

REFUND = Path(__file__).resolve().parents[2] / "docs" / "examples" / "policies" / "refund_needs_manager.machine.yaml"


def kernel() -> RuntimeKernel:
    return RuntimeKernel(policies=policy.PolicySet([spec.load_file(REFUND)]))


def test_a_snapshot_says_its_format_and_carries_the_policy_state() -> None:
    k = kernel()
    k.policies.offer("dp_scheduler.call", {"tool": "refund", "args": {"amount": 250}})
    snap = k.snapshot()
    assert snap["format"] == CHECKPOINT_FORMAT == 2
    assert snap["machines"] == {"refund_needs_manager": {"approval": "asked"}}


def test_a_format_2_snapshot_puts_the_policy_state_back() -> None:
    k = kernel()
    k.policies.offer("dp_scheduler.call", {"tool": "refund", "args": {"amount": 250}})
    k.policies.offer("dp_scheduler.resolved", {"answer": "allow"})
    other = kernel()
    other.restore(k.snapshot())
    assert other.policies.encode() == {"refund_needs_manager": {"approval": "given"}}
    assert other.policies.offer("dp_scheduler.call", {"tool": "refund", "args": {"amount": 250}}) == "allow"


def test_a_format_1_snapshot_still_restores_and_the_tables_start_at_their_first_state() -> None:
    k = kernel()
    k.transition(UserInputReceived(user_turn_id="t1", text="hi"))
    old = {key: value for key, value in k.snapshot().items() if key in ("q", "run", "pattern_plugin_id")}  # format 1
    fresh = kernel()
    fresh.policies.offer("dp_scheduler.call", {"tool": "refund", "args": {"amount": 250}})
    fresh.restore(old)
    assert fresh.policies.encode() == {"refund_needs_manager": {"approval": "none"}}
    fresh.transition(CtxAssemblyComplete())  # the turn goes on from where the old checkpoint was


def test_a_later_format_is_refused_not_read_with_parts_dropped() -> None:
    snap = kernel().snapshot()
    snap["format"] = CHECKPOINT_FORMAT + 1
    with pytest.raises(CheckpointVersionError, match="formats 1 and 2"):
        kernel().restore(snap)


def test_the_state_of_a_table_this_agent_does_not_have_is_refused() -> None:
    snap = kernel().snapshot()
    snap["machines"]["a_policy_that_is_gone"] = {"x": 1}
    with pytest.raises(ValueError, match="not tables of this agent"):
        kernel().restore(snap)


def test_a_step_that_fails_puts_the_policy_state_back_with_the_rest() -> None:
    k = kernel()
    saved = k._snapshot()
    k.policies.offer("dp_scheduler.call", {"tool": "refund", "args": {"amount": 250}})
    assert k.policies.encode() == {"refund_needs_manager": {"approval": "asked"}}
    k._restore(saved)
    assert k.policies.encode() == {"refund_needs_manager": {"approval": "none"}}


def test_a_frozen_capture_of_the_kernel_carries_the_policy_state_too() -> None:
    from mas.runtime.session.cow import capture_kernel, restore_kernel

    k = kernel()
    k.policies.offer("dp_scheduler.call", {"tool": "refund", "args": {"amount": 250}})
    captured = capture_kernel(k)
    k.policies.offer("dp_scheduler.resolved", {"answer": "block"})
    restore_kernel(k, captured)
    assert k.policies.encode() == {"refund_needs_manager": {"approval": "asked"}}
    assert captured.materialize()["machines"] == {"refund_needs_manager": {"approval": "asked"}}
