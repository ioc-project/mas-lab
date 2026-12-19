#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""In-process agent_comm plugin — implementations live here, not in runtime."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence

from mas.library.standard.lib.comm.context import outgoing_context
from mas.library.standard.lib.comm.local_link import LocalLinkBase
from mas.library.standard.lib.comm.message import message_envelope
from mas.library.standard.lib.comm.payload import (
    MAX_MESSAGE_SIZE,
    STEER_INTENT,
    check_message_size,
    dispatch_steer,
    inbound_payload,
    require_honoured_intent,
    send_result,
)
from mas.library.standard.lib.comm.receive_host import ensure_receive_host, sender_waits
from mas.library.standard.lib.comm.send_context import align_send
from mas.runtime.boundary.agentcomm.carried import Offer, Profile
from mas.runtime.boundary.agentcomm.protocol import AgentCommContract, SendContext
from mas.runtime.boundary.control.contract import ControlContract
from mas.runtime.boundary.receive_api import InboxHost

RunTurnFn = Callable[[str, str, int, str, str], Awaitable[str]]


class LocalAgentComm(LocalLinkBase, AgentCommContract):
    """Agent communication over the current in-process workflow bus.

    The turn runs in this process, so ``headers`` are the ambient headers of
    the target turn. Only hop-safe keys ride a later send from that turn.
    ``inform`` and ``ask`` still run that turn and wait for it. The peer
    sees a text label as a hint; sender and intent are also on
    ``inbound_send()``. ``steer`` calls ``ControlContract.steer`` when this
    link was built with ``control`` and the target is on ``steer_peers``.
    ``steer_peers`` maps the target name to that agent's control session;
    the send ``context_id`` is not the session. The ``control`` object is
    re-scoped to this sender, surface ``peer``, ``steer`` only, and those
    sessions, even if the caller passed an admin handle.
    """

    def __init__(
        self,
        run_turn: RunTurnFn,
        *,
        agent_id: str = "",
        session: str = "",
        max_message_size: int = MAX_MESSAGE_SIZE,
        control: ControlContract | None = None,
        steer_peers: Mapping[str, str] | Sequence[str] | None = None,
        inbox_of: Callable[[str], InboxHost] | None = None,
    ) -> None:
        super().__init__(agent_id=agent_id, control=control, steer_peers=steer_peers)
        self._run_turn = run_turn
        self._max_message_size = max_message_size
        self.session = str(session or "")
        self._inbox_of = inbox_of
        self._fallback: InboxHost | None = None

    def close(self) -> None:
        return None

    def _plan(
        self,
        task: str,
        headers: dict[str, str] | None,
        context: SendContext | None,
    ) -> tuple[dict[str, str], str, str, str, str, str, str, Mapping[str, str]]:
        check_message_size(task, max_size=self._max_message_size)
        headers, context = align_send(headers, context, sender=self.agent_id or None, session=self.session)
        kind = require_honoured_intent(self, context.intent)
        payload = inbound_payload(task, sender=context.sender, intent=kind)
        return headers, kind, payload, context.sender, context.mode, context.session, context.message_id, context.fields

    def inbox(self, agent_id: str) -> InboxHost:
        """The inbox of ``agent_id``: the one that agent owns. With no directory, one host serves every agent."""
        if self._inbox_of is not None:
            return self._inbox_of(str(agent_id))
        if self._fallback is None:
            self._fallback = ensure_receive_host(None, self._run_turn)
        assert self._fallback is not None
        return self._fallback

    def _steer(self, target_agent_id: str, text: str, *, mode: str) -> str:
        name = str(target_agent_id)
        return dispatch_steer(
            self._control,
            session_id=self._steer_sessions.get(name, ""),
            text=text,
            mode=mode,
            target=name,
            allowed=self._steer_sessions,
            sender=self.agent_id,
        )

    async def anegotiate(self, target_agent_id: str, sender: str, offer: Offer) -> Profile:
        """Carried state, negotiation: the peer's inbox answers the offer. The contract's one call a link adds."""
        return self.inbox(str(target_agent_id)).accept_offer(str(target_agent_id), sender, offer)

    async def _deliver(
        self,
        target_agent_id: str,
        headers: dict[str, str],
        kind: str,
        payload: str,
        sender: str,
        *,
        correlation_id: int,
        caller_call_id: str,
        context_id: str,
        session: str,
        message_id: str,
        fields: Mapping[str, str],
        carried: Mapping[str, str | int] | None = None,
    ) -> str:
        env, _ignored = message_envelope(
            sender=sender,
            recipient=str(target_agent_id),
            body=payload,
            session=session,
            intent=kind,
            headers=headers,
            fields=fields,
            message_id=message_id,
            carried=carried,
        )
        host = self.inbox(str(target_agent_id))
        context_id = outgoing_context(context_id, sender, str(target_agent_id), kind)
        with sender_waits(self.inbox(sender) if sender else None, sender, session, kind):
            result = await host.aput(
                env,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
                context_id=context_id,
            )
        return send_result(kind, result)

    async def asend(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        headers: dict[str, str] | None = None,
        context: SendContext | None = None,
    ) -> str:
        headers, kind, payload, sender, mode, session, message_id, fields = self._plan(task, headers, context)
        if kind == STEER_INTENT:
            return self._steer(target_agent_id, task, mode=mode)
        return await self._deliver(
            target_agent_id,
            headers,
            kind,
            payload,
            sender,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
            session=session,
            message_id=message_id,
            fields=fields,
            carried=context.carried if context is not None else None,
        )
