#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An agent loop behind the agent's inbox: how a request from outside reaches a loop."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from mas.library.standard.lib.comm.headers import merge_headers
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.message import message_envelope
from mas.runtime.boundary.loop import LoopTask

_USER = "user"


class LoopInbox:
    """The agent's inbox in front of a loop: a request is a message put to the agent like any other.

    A listener or a driver never runs a turn itself. ``put`` admits, queues and runs it through ``loop``, so a request
    from a peer or a user meets the same slot, queue and turn rules as one from any other transport. ``key`` is the
    conversation (the context id); the inbox's own session is one for its life.
    """

    def __init__(self, agent: str, loop: Any, mailbox: SessionTurnMailbox | None = None) -> None:
        from mas.library.standard.lib.comm.receive_host import ReceiveHost

        self.agent = agent
        self.session = uuid.uuid4().hex  # one session for the inbox's life: each conversation is a context in it
        self.host = ReceiveHost(mailbox or SessionTurnMailbox(), server=True, send=self._turn)
        self._loop = loop

    def _turn(self, recipient: str, text: str, correlation_id: int, caller_call_id: str, context_id: str) -> Any:
        del recipient
        from mas.runtime.boundary.agentcomm.protocol import inbound_send

        got = inbound_send()
        return self._loop.run(
            LoopTask(
                text=text,
                context_id=context_id,
                turn_id=got.id,
                caller="" if got.sender == _USER else got.sender,
                headers=merge_headers(None),
                parent_call_id=caller_call_id,
                upstream_correlation_id=correlation_id or None,
            )
        )

    def put(
        self,
        prompt: str,
        *,
        key: str,  # the conversation: the A2A contextId, behind its caller
        caller: str,
        turn_id: str,
        parent_call_id: str,
        upstream: int | None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        env, _ = message_envelope(
            sender=caller or _USER,
            recipient=self.agent,
            body=prompt,
            session=self.session,
            headers=merge_headers(dict(headers or {})),
            message_id=turn_id,
        )
        return self.host.put(env, correlation_id=upstream or 0, caller_call_id=parent_call_id, context_id=key)

    def close(self) -> None:
        self.host.close()
