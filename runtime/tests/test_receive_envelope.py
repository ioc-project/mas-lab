#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Inbox envelope: frozen core, reserved fields, caller forgeries dropped."""

from __future__ import annotations

import pytest
from mas.runtime.contracts.receive_api import RESERVED_FIELDS, Envelope, split_fields


def test_envelope_headers_and_fields_are_a_copy() -> None:
    headers = {"traceparent": "00-aa-bb-01"}
    fields = {"intent": "task", "x.ring.token": "1"}
    env = Envelope(
        id="1",
        session="s",
        sender="a",
        recipient="b",
        sent_at=1.0,
        body="hi",
        fields=fields,
        headers=headers,
    )
    headers["traceparent"] = "changed"
    fields["intent"] = "ask"
    assert env.headers["traceparent"] == "00-aa-bb-01"
    assert env.intent == "task"
    with pytest.raises(TypeError):
        env.headers["x"] = "y"  # type: ignore[index]
    with pytest.raises(AttributeError):
        env.body = "nope"  # type: ignore[misc]


def test_split_fields_drops_link_set_names_and_keeps_reserved_and_namespaced() -> None:
    kept, ignored = split_fields(
        {
            "sender": "evil",
            "session": "other",
            "intent": "inform",
            "channel": "room",
            "x.ring.token": "t",
            "not-namespaced": "nope",
        }
    )
    assert kept == {"intent": "inform", "channel": "room", "x.ring.token": "t"}
    assert "sender" in ignored
    assert "session" in ignored
    assert "not-namespaced" in ignored
    assert RESERVED_FIELDS >= {"channel", "intent", "reply_to", "in_reply_to", "ttl_s"}


def test_channel_and_reply_to_are_read_from_fields() -> None:
    env = Envelope(
        id="m",
        session="s",
        sender="a",
        recipient="b",
        sent_at=0,
        body="x",
        fields={"channel": "alerts", "reply_to": "a", "intent": "publish"},
    )
    assert env.channel == "alerts"
    assert env.reply_to == "a"
    assert env.intent == "publish"
