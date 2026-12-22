# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Provenance across delegation, the parts a library owns: a stack over a link that carries no headers, the root of
a request, and the ids a kernel record keeps."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mas.library.standard.lib.comm import receive_host
from mas.library.standard.lib.comm.headers import bound_headers
from mas.library.standard.lib.observability.native.emit_transition import project_transition
from mas.library.standard.lib.observability.native.project import boundary_dict_from_transition
from mas.library.standard.lib.observability.native.transform import TransformContext
from mas.library.standard.lib.stack import Envelope, Stack, StackError
from mas.runtime.contracts.observability import TransitionEvent
from mas.runtime.transport import emit
from mas.testkit.mocks.layer import MockLower

IN_TRACE = {"traceparent": "00-" + "4" * 32 + "-" + "d" * 16 + "-01"}


class _NoHeaders(MockLower):
    USES = frozenset({"delegation.send", "delegation.send_wait", "delegation.sender"})


def _send(stack: Stack, payload: str = "m") -> Any:
    return asyncio.run(stack.asend(Envelope(payload=payload, meta={"target": "b", "sender": "a", "session": "s"})))


def test_a_stack_rejects_an_untraced_mode_it_does_not_know() -> None:
    with pytest.raises(ValueError, match="untraced"):
        Stack([MockLower()], untraced="ignore")


def test_a_send_in_a_trace_over_a_link_without_headers_is_refused_or_reported() -> None:
    link = _NoHeaders()
    with bound_headers(IN_TRACE):
        with pytest.raises(StackError, match="provenance.not_carried"):
            _send(Stack([link]))
        assert link.seen == []
        events: list[Any] = []
        saved = (emit.is_enabled, emit.emit_transport)
        emit.is_enabled, emit.emit_transport = lambda: True, events.append  # type: ignore[assignment]
        try:
            assert _send(Stack([_NoHeaders()], untraced="report")) == "ok"
        finally:
            emit.is_enabled, emit.emit_transport = saved  # type: ignore[assignment]
    assert [e.attributes["event"] for e in events] == ["provenance_not_carried"]


def test_a_report_with_transport_observability_off_still_sends() -> None:
    link = _NoHeaders()
    with bound_headers(IN_TRACE):
        assert _send(Stack([link], untraced="report")) == "ok"
    assert "traceparent" not in link.seen[0].headers


def test_a_send_that_belongs_to_no_trace_over_such_a_link_goes_through() -> None:
    link = _NoHeaders()
    assert _send(Stack([link])) == "ok"
    assert len(link.seen) == 1


def test_a_link_that_cannot_say_what_it_carries_is_read_as_carrying_headers() -> None:
    class Mute(MockLower):
        def uses(self):
            raise RuntimeError("cannot say")

    link = Mute()
    assert _send(Stack([link])) == "ok"
    assert "traceparent" in link.seen[0].headers


def test_the_root_of_a_request_is_written_when_transport_observability_is_on() -> None:
    events: list[Any] = []
    saved = (receive_host.is_enabled, receive_host.emit_transport)
    receive_host.is_enabled, receive_host.emit_transport = lambda: True, events.append  # type: ignore[assignment]
    try:
        receive_host._emit_ingress(IN_TRACE["traceparent"], "a", "s")
    finally:
        receive_host.is_enabled, receive_host.emit_transport = saved  # type: ignore[assignment]
    (event,) = events
    assert event.attributes["event"] == "ingress" and event.attributes["span_id"] == "d" * 16
    assert event.attributes["trace_id"] == "4" * 32


def test_the_root_is_not_written_when_transport_observability_is_off_and_never_fails_the_turn() -> None:
    events: list[Any] = []
    saved = (receive_host.is_enabled, receive_host.emit_transport)
    receive_host.is_enabled, receive_host.emit_transport = lambda: False, events.append  # type: ignore[assignment]
    try:
        receive_host._emit_ingress(IN_TRACE["traceparent"], "a", "s")
        assert events == []

        def boom(_event: Any) -> None:
            raise RuntimeError("sink down")

        receive_host.is_enabled, receive_host.emit_transport = lambda: True, boom  # type: ignore[assignment]
        receive_host._emit_ingress(IN_TRACE["traceparent"], "a", "s")  # swallowed
    finally:
        receive_host.is_enabled, receive_host.emit_transport = saved  # type: ignore[assignment]


def test_a_kernel_record_keeps_the_trace_and_the_cause_of_its_event() -> None:
    event = TransitionEvent(
        contract_id="tool",
        mealy_symbol="work",
        phase="start",
        agent_id="c",
        trace_id="4" * 32,
        parent_span_id="d" * 16,
    )
    assert boundary_dict_from_transition(event)["parent_span_id"] == "d" * 16
    rows = project_transition(event, transforms=[], ctx=TransformContext(agent_id="c", run_id="r"))
    assert rows and all(r["trace_id"] == "4" * 32 and r["parent_span_id"] == "d" * 16 for r in rows)
    bare = TransitionEvent(contract_id="tool", mealy_symbol="work", phase="start", agent_id="c", trace_id="")
    assert "trace_id" not in boundary_dict_from_transition(bare)
