#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``send`` kind of a call."""

from __future__ import annotations

from mas.runtime.layers.call import CALL, announce, send_call, send_call_of
from mas.runtime.layers.target import call_is_idempotent, call_target, classifier_for
from mas.runtime.reliability.classify import classify_llm_failure, classify_tool_exception
from mas.runtime.schema.egress import InvokeEngineIo


async def test_a_send_is_a_call_of_its_own_kind_that_repeats_only_when_it_says_so() -> None:
    io = InvokeEngineIo(correlation_id=1, op="TRANSPORT_MSG")
    assert send_call() is None
    token = announce(send_call_of("bob", {"text": "hi"}, headers={"traceparent": "t"}))
    try:
        call = send_call()
        assert (call.kind, call.target, dict(call.headers)) == ("send", "peer:bob", {"traceparent": "t"})
        assert call_target(None, io) == "peer:bob"
        assert call_is_idempotent(None, io) is False
        assert classifier_for(io) is classify_tool_exception
    finally:
        CALL.reset(token)
    assert call_target(None, io) is None
    token = announce(send_call_of("bob", {}, idempotent=True, deadline_s=2.0))
    try:
        assert call_is_idempotent(None, io) is True and send_call().meta["deadline_s"] == 2.0
    finally:
        CALL.reset(token)
    assert classifier_for(InvokeEngineIo(correlation_id=1, op="LLM_CALL")) is classify_llm_failure
