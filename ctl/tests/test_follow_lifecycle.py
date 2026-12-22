#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The inbox of an agent follows the lifecycle of its kernel (``docs/references/run-lifecycle.md``)."""

from __future__ import annotations

from mas.ctl.executor.mas_session import follow_lifecycle
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ABORTED, PAUSED, RUNNING, ReceiveHost
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.kernel.config import KernelConfig


def _instance() -> RuntimeInstance:
    return RuntimeInstance.from_parts(config=KernelConfig(), engine=SimulatedEngine())


def test_the_inbox_pauses_resumes_and_aborts_with_its_kernel() -> None:
    host, instance = ReceiveHost(SessionTurnMailbox(), open_sessions={"s"}), _instance()
    follow_lifecycle(host, instance)
    instance.pause()
    assert host._life("s") == PAUSED
    instance.resume()
    assert host._life("s") == RUNNING
    instance.abort()
    assert host._life("s") == ABORTED


def test_a_stand_in_without_a_lifecycle_is_left_alone() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s"})
    follow_lifecycle(host, None)
    follow_lifecycle(host, object())
    assert host._life("s") == RUNNING
