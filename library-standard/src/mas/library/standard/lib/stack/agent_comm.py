#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent-communication call signature of a stack: ``send(target, task, ...)`` as an ``Envelope`` and back.

Links and decorators written before layers reach a stack through ``legacy.adapt_legacy``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from mas.library.standard.lib.comm.send_context import align_send
from mas.library.standard.lib.stack.envelope import Envelope
from mas.library.standard.lib.stack.exchange import DIRECTION, IN, OPERATION, TASK
from mas.library.standard.lib.stack.layer import Handler
from mas.library.standard.lib.stack.session import SESSION_HOOK_META
from mas.runtime.aio import acall
from mas.runtime.boundary.agentcomm.protocol import SendContext, bound_hop

_META_KEYS = ("correlation_id", "caller_call_id", "context_id")


def to_envelope(
    target_agent_id: str,
    task: str,
    *,
    correlation_id: int = 0,
    caller_call_id: str = "",
    context_id: str = "",
    headers: dict[str, str] | None = None,
    context: SendContext | None = None,
) -> Envelope:
    """The call, as the message a stack carries."""
    outgoing, ctx = align_send(headers, context)
    return Envelope(
        payload=task,
        headers=outgoing,
        meta={
            "target": target_agent_id,
            "correlation_id": correlation_id,
            "caller_call_id": caller_call_id,
            "context_id": context_id,
            "intent": ctx.intent,
            "sender": ctx.sender,
            "mode": ctx.mode,
            "session": ctx.session,
            "message_id": ctx.message_id,
            "fields": dict(ctx.fields),
            "carried": dict(ctx.carried),
        },
    )


def inbound_envelope(
    task: str,
    *,
    sender: str = "",
    intent: str = "task",
    correlation_id: int = 0,
    caller_call_id: str = "",
    context_id: str = "",
    session: str = "",
    fields: Mapping[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Envelope:
    """A received request, as the envelope a transport hands to its inbound chain."""
    return Envelope(
        payload=task,
        headers=dict(headers or {}),
        meta={
            OPERATION: TASK,
            DIRECTION: IN,
            "sender": sender,
            "intent": intent,
            "correlation_id": correlation_id,
            "caller_call_id": caller_call_id,
            "context_id": context_id,
            "session": session,
            "fields": dict(fields or {}),
        },
    )


def turn_handler(run_turn: Callable[..., Any], agent_id: str, host: Any | None = None) -> Handler:
    """The top of an inbound chain: a request to ``agent_id`` enters its inbox ``host`` like any message does (its
    queue, its busy state, its ``turn_end``); with no inbox, the session turn is called as a link calls it."""

    async def handle(envelope: Envelope) -> Any:
        meta = envelope.meta
        task = str(envelope.payload if envelope.payload is not None else "")
        args = (
            int(meta.get("correlation_id") or 0),
            str(meta.get("caller_call_id") or ""),
            str(meta.get("context_id") or ""),
        )
        with bound_hop(str(meta.get("task_id") or "")):  # the transport's id for this work: the A2A task id
            if host is None:
                return await acall(run_turn, agent_id, task, *args)
            from mas.library.standard.lib.comm.message import message_envelope

            env, _ignored = message_envelope(
                sender=str(meta.get("sender") or ""),
                recipient=agent_id,
                body=task,
                session=str(meta.get("session") or "") or host.fallback_session or "session",
                intent=str(meta.get("intent") or "") or "task",
                headers=dict(envelope.headers),
                fields=dict(meta.get("fields") or {}),
                message_id=str(meta.get("message_id") or ""),
                carried=dict(meta.get("carried") or {}),
            )
            offer = meta.get("carried_offer")
            if offer is not None:
                # the peer's offer travelled with the message (a protocol with no exchange of its own): settle it first
                host.accept_offer(agent_id, str(meta.get("sender") or ""), offer)
            host.note_received()
            return await host.aput(env, correlation_id=args[0], caller_call_id=args[1], context_id=args[2])

    return handle


def call_kwargs(envelope: Envelope) -> dict[str, Any]:
    """The ``send(target, task, **kwargs)`` keywords for an envelope."""
    meta = envelope.meta
    headers = dict(envelope.headers)
    return {
        **{key: meta.get(key, 0 if key == "correlation_id" else "") for key in _META_KEYS},
        "headers": headers,
        "context": SendContext(
            headers=headers,
            intent=str(meta.get("intent") or ""),
            sender=str(meta.get("sender") or ""),
            mode=str(meta.get("mode") or ""),
            metadata=dict(meta.get("metadata") or {}),
            session_hook=meta.get(SESSION_HOOK_META),
            message_id=str(meta.get("message_id") or ""),
            session=str(meta.get("session") or ""),
            fields=dict(meta.get("fields") or {}),
            carried=dict(meta.get("carried") or {}),
        ),
    }
