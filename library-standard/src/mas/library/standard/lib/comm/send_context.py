#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Helpers around the runtime ``SendContext`` envelope."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from mas.runtime.boundary.agentcomm.protocol import SendContext, current_session


def merge_send_context(
    headers: Mapping[str, str] | None,
    context: SendContext | None,
    *,
    sender: str | None = None,
    session: str | None = None,
) -> SendContext:
    """Build a new envelope. Explicit ``headers`` replace ``context.headers``.

    Merge (keep ``context.headers``) only when ``headers`` is ``None``.
    ``sender`` and ``session`` replace any caller value. Omit them to keep the
    values from ``context`` (empty if there is none). An empty ``session`` falls
    back to the session the host bound around this turn.
    """
    if headers is not None:
        outgoing = dict(headers)
    elif context is not None:
        outgoing = dict(context.headers)
    else:
        outgoing = {}
    intent = context.intent if context is not None else ""
    mode = context.mode if context is not None else ""
    if sender is None:
        sender = context.sender if context is not None else ""
    if session is None:
        session = context.session if context is not None else ""
    session = str(session or current_session() or "")
    fields = context.fields if context is not None else {}
    message_id = context.message_id if context is not None else ""
    return SendContext(
        headers=outgoing,
        intent=intent,
        sender=sender,
        mode=mode,
        session=session,
        fields=fields,
        message_id=message_id,
        metadata=context.metadata if context is not None else {},
        service=context.service if context is not None else "",
        session_hook=context.session_hook if context is not None else None,
        carried=context.carried if context is not None else {},
    )


def align_send(
    headers: Mapping[str, str] | None,
    context: SendContext | None,
    *,
    sender: str | None = None,
    session: str | None = None,
) -> tuple[dict[str, str], SendContext]:
    """One envelope. Explicit ``headers`` replace; otherwise keep ``context.headers``."""
    ctx = merge_send_context(headers, context, sender=sender, session=session)
    outgoing = dict(ctx.headers)
    return outgoing, replace(ctx, headers=outgoing)
