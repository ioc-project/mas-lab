#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A SLIM link lists the peers it knows and probes its node connection; with ``typed_errors`` failures are typed.

Runs on the in-process node stand-in, never on a real node."""

from __future__ import annotations

import time

import pytest
import slim_node_fake as slim_fake
from library_ioa.plugins.slim.agent_comm import _typed_send_failure
from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import can_list, can_probe
from test_slim_comm import (  # noqa: F401  (the autouse fixture patches the bindings for this module too)
    _desk,
    _patch_slim_bindings,
    _set_run_turn,
)

FakeWorld = slim_fake.FakeWorld


async def test_it_lists_the_peers_it_has_reached() -> None:
    FakeWorld.reset()
    desk = _desk()
    a, b = desk.link("a"), desk.link("b")
    assert can_list(a) and can_probe(a)
    assert await a.listing() == ()
    assert await a.asend("b", "hi")
    assert await a.listing() == ("b",)
    assert await b.listing() == ()  # b has reached nobody


async def test_probe_answers_for_a_running_link_and_not_for_a_stopped_one() -> None:
    FakeWorld.reset()
    desk = _desk()
    a, b = desk.link("a"), desk.link("b")
    assert (await a.probe()).ok is True
    await a.asend("b", "hi")
    assert (await a.probe()).ok is True
    a.stop()
    down = await a.probe()
    assert down.ok is False and down.error
    del b


async def test_by_default_a_slow_peer_is_an_agent_comm_error() -> None:
    FakeWorld.reset()
    desk = _desk(timeout_s=0.25, reply_timeout_s=0.3)
    a, b = desk.link("a"), desk.link("b")
    _set_run_turn(b, lambda task: (time.sleep(0.8), "late")[1])
    with pytest.raises(AgentCommError) as raised:
        await a.asend("b", "first")
    assert not isinstance(raised.value, ClassifiedFailure)


async def test_with_typed_errors_a_timeout_after_the_request_left_is_sent() -> None:
    FakeWorld.reset()
    desk = _desk(timeout_s=0.25, reply_timeout_s=0.3)
    a, b = desk.link("a"), desk.link("b")
    a.typed_errors = True
    _set_run_turn(b, lambda task: (time.sleep(0.8), "late")[1])
    with pytest.raises(ClassifiedFailure) as raised:
        await a.asend("b", "first")
    assert raised.value.sent is True and raised.value.failure_class is FailureClass.TRANSIENT
    assert raised.value.code == "TIMEOUT"


async def test_with_typed_errors_a_stopped_link_never_sent_anything() -> None:
    FakeWorld.reset()
    desk = _desk()
    a, _b = desk.link("a"), desk.link("b")
    a.typed_errors = True
    await a.asend("b", "hi")
    a.stop()
    with pytest.raises(ClassifiedFailure) as raised:
        await a.asend("b", "again")
    assert raised.value.sent is False and raised.value.failure_class is FailureClass.UNAVAILABLE


async def test_with_typed_errors_our_own_refusals_stay_refusals() -> None:
    FakeWorld.reset()
    desk = _desk()
    a, _b = desk.link("a"), desk.link("b")
    a.typed_errors = True
    with pytest.raises(AgentCommError) as raised:
        await a.asend("not a name!", "hi")
    assert not isinstance(raised.value, ClassifiedFailure)


def test_what_the_peer_answered_is_not_the_transports() -> None:
    declined = AgentCommError("peer handler failed")
    assert _typed_send_failure(declined, 2) is declined


async def test_a_route_stage_asks_for_typed_failures_of_a_link_that_has_them_off() -> None:
    from mas.runtime.reliability.provider_caps import requesting_typed

    FakeWorld.reset()
    desk = _desk()
    a, _b = desk.link("a"), desk.link("b")
    await a.asend("b", "hi")
    a.stop()
    with requesting_typed(), pytest.raises(ClassifiedFailure) as raised:
        await a.asend("b", "again")
    assert raised.value.sent is False
