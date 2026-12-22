#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.types import LifecycleState
from mas.runtime.schema.ingress import UserInputReceived
from mas.runtime.session.cow import capture_kernel, restore_kernel


def test_capture_kernel_is_isolated_from_later_mutation() -> None:
    kernel = RuntimeKernel()
    cow = capture_kernel(kernel)
    kernel.q.ctrl = LifecycleState.STOPPED
    kernel.q.assign("cot_pass", 9)
    assert cow.q.ctrl == LifecycleState.RUNNING
    assert cow.q.cot_pass == 0


def test_a_step_after_a_capture_leaves_the_capture_as_it_was() -> None:
    kernel = RuntimeKernel()
    cow = capture_kernel(kernel)
    kernel.transition(UserInputReceived(user_turn_id="u1", text="hi"))
    assert cow.q.dp != kernel.q.dp and not cow.run.events


def test_a_capture_restored_twice_gives_the_same_kernel() -> None:
    kernel = RuntimeKernel()
    cow = capture_kernel(kernel)
    for _ in range(2):
        kernel.transition(UserInputReceived(user_turn_id="u1", text="hi"))
        restore_kernel(kernel, cow)
        assert kernel.q.dp == cow.q.dp and not kernel.run.events
