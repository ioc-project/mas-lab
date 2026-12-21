#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The optional capabilities of a protocol provider: ``sent`` of a failure, the probe that never raises."""

from __future__ import annotations

import asyncio
import socket

import httpx
import pytest
from mas.runtime.reliability.classes import CircuitOpenError, ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import (
    Probe,
    can_list,
    can_probe,
    mark_unsent,
    names_of,
    probe_of,
    request_sent,
    requesting_typed,
    scanner_of,
    timed_probe,
    typed_failure,
    typed_requested,
)

REQ = httpx.Request("POST", "http://peer.invalid/v1")


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectError("refused", request=REQ),
        httpx.ConnectTimeout("slow connect", request=REQ),
        httpx.PoolTimeout("no connection", request=REQ),
        ConnectionRefusedError(),
        socket.gaierror(8, "no such host"),
        CircuitOpenError("llm:m", reset_timeout_s=1),
        ExceptionGroup("g", [httpx.ConnectError("refused", request=REQ)]),
    ],
)
def test_a_failure_before_the_request_left_is_not_sent(exc: BaseException) -> None:
    assert request_sent(exc) is False
    assert typed_failure(exc).sent is False


@pytest.mark.parametrize(
    "exc",
    [httpx.ReadTimeout("no answer", request=REQ), httpx.RemoteProtocolError("cut", request=REQ), TimeoutError()],
)
def test_a_failure_after_the_request_left_is_sent(exc: BaseException) -> None:
    assert typed_failure(exc).sent is True


def test_the_class_follows_the_cause() -> None:
    assert typed_failure(ConnectionRefusedError()).failure_class is FailureClass.UNAVAILABLE
    assert typed_failure(TimeoutError()).failure_class is FailureClass.TRANSIENT
    assert typed_failure(TimeoutError(), sent=False).sent is False


def test_a_typed_failure_keeps_its_sent() -> None:
    failure = ClassifiedFailure("x", failure_class=FailureClass.FATAL)
    failure.sent = False
    assert typed_failure(failure) is failure and failure.sent is False


class _Probing:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def listing(self):
        return ["a"]

    async def probe(self) -> Probe:
        if self.fail:
            raise ConnectionRefusedError("down")
        return Probe(ok=True, latency_s=0.01)


def test_probe_never_raises() -> None:
    assert can_list(_Probing()) and can_probe(_Probing()) and scanner_of(object()) is None
    assert asyncio.run(probe_of(_Probing())).ok is True
    down = asyncio.run(probe_of(_Probing(fail=True)))
    assert down.ok is False and down.error
    assert asyncio.run(probe_of(object())).ok is True  # no probe: not known to be down


def test_a_probe_that_answers_a_value_or_runs_too_long() -> None:
    class _Truthy:
        async def probe(self) -> bool:
            return True

    class _Slow:
        async def probe(self) -> Probe:
            await asyncio.sleep(5)
            return Probe(ok=True)

    assert asyncio.run(probe_of(_Truthy())).ok is True
    slow = asyncio.run(probe_of(_Slow(), timeout_s=0.01))
    assert slow.ok is False and slow.error  # a probe that runs past its time is a failed one
    assert asyncio.run(probe_of(_Probing(), timeout_s=5)).ok is True


def test_a_timed_probe_is_the_time_of_the_check_or_the_failure_it_raised() -> None:
    async def fine() -> None:
        return None

    async def refused() -> None:
        raise ConnectionRefusedError("down")

    assert asyncio.run(timed_probe(fine)).ok is True
    down = asyncio.run(timed_probe(refused))
    assert down.ok is False and down.error


def test_typed_failures_are_requested_for_the_length_of_a_block() -> None:
    assert typed_requested() is False
    with requesting_typed():
        assert typed_requested() is True
    assert typed_requested() is False


def test_mark_unsent_says_the_request_never_left() -> None:
    plain = mark_unsent(RuntimeError("no key"))
    assert request_sent(plain) is False
    typed = mark_unsent(ClassifiedFailure("x", failure_class=FailureClass.FATAL))
    assert typed.sent is False


def test_the_cause_decides_sent_and_class_through_groups_and_chains() -> None:
    inner = ConnectionRefusedError("refused")
    wrapped = RuntimeError("outer")
    wrapped.__cause__ = inner
    assert request_sent(wrapped) is False
    group = ExceptionGroup("many", [ValueError("x"), socket.gaierror("no host")])
    assert request_sent(group) is False
    assert typed_failure(wrapped).failure_class is FailureClass.UNAVAILABLE
    assert typed_failure(ConnectionResetError("reset")).failure_class is FailureClass.TRANSIENT
    assert request_sent(ConnectionResetError("reset")) is True
    assert typed_failure(httpx.ReadTimeout("slow", request=REQ), message="m").sent is True
    assert typed_failure(ValueError("plain")).failure_class in set(FailureClass)


def test_names_of_keeps_distinct_non_empty_names_in_order() -> None:
    class _Named:
        name = " c "

    assert names_of(["a", {"name": "b"}, _Named(), "a", "", {"name": " "}, 3]) == ("a", "b", "c")
