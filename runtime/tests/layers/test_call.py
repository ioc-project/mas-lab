#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The Call envelope: nesting, legacy adapters, and the Reply view."""

from __future__ import annotations

import pytest
from mas.runtime.layers.call import CALL, Call, Reply, announce, llm_payload, tool_call, tool_call_of
from mas.runtime.schema.ingress import EngineIoReturn


def test_tool_call_targets_and_nesting():
    parent = announce(tool_call_of("delegate_to_bob", {"a": 1}, owner=1, cid=3))
    try:
        assert tool_call().target == "peer:bob"
        child = announce(Call("llm", {"model": "m"}))
        try:
            assert llm_payload() == {"model": "m"}
            assert tool_call().name == "delegate_to_bob"  # the parent's tool call is still visible
        finally:
            CALL.reset(child)
    finally:
        CALL.reset(parent)
    assert tool_call() is None and llm_payload() is None


def test_call_is_frozen_and_reply_views_the_return():
    with pytest.raises(AttributeError):
        Call("tool").kind = "llm"  # type: ignore[misc]
    ok = EngineIoReturn(correlation_id=1, response_kind="MODEL_TEXT", next_step="STOP", text="hi")
    bad = ok.model_copy(update={"failure_class": "transient"})
    assert Reply(ok).ok and Reply(ok).text == "hi"
    assert not Reply(bad).ok and Reply(bad).failure_class == "transient"
