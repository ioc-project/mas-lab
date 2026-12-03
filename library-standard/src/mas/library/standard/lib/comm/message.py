#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Build an inbox ``Envelope`` from a send: link-set identity, caller fields split."""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping

from mas.runtime.boundary.agentcomm.protocol import bound_inbound, current_wait_path
from mas.runtime.boundary.receive_api import Envelope, split_fields


def message_envelope(
    *,
    sender: str,
    recipient: str,
    body: str,
    session: str = "",
    intent: str = "task",
    channel: str = "",
    headers: Mapping[str, str] | None = None,
    fields: Mapping[str, str] | None = None,
    message_id: str = "",
    sent_at: float | None = None,
    wait_path: tuple[str, ...] | None = None,
) -> tuple[Envelope, tuple[str, ...]]:
    """An envelope the link stamped. Reserved names in ``fields`` that are link-set are dropped."""
    raw = dict(fields or {})
    if intent:
        raw.setdefault("intent", intent)
    if channel:
        raw.setdefault("channel", channel)
    kept, ignored = split_fields(raw)
    env = Envelope(
        id=str(message_id or uuid.uuid4()),
        session=str(session or ""),
        sender=str(sender or ""),
        recipient=str(recipient or ""),
        sent_at=time.time() if sent_at is None else float(sent_at),
        body=str(body),
        fields=kept,
        headers=dict(headers or {}),
        wait_path=current_wait_path() if wait_path is None else wait_path,
    )
    return env, ignored


def bound_envelope(env: Envelope):
    """Bind ``inbound_send()`` from an envelope."""
    return bound_inbound(
        sender=env.sender,
        intent=env.intent,
        session=env.session,
        channel=env.channel,
        id=env.id,
        reply_to=env.reply_to,
        fields=env.fields,
        wait_path=env.wait_path,
    )
