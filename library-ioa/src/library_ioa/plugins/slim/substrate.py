#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The SLIM substrate: a named peer on a node that opens and accepts duplex byte streams.

Every protocol that rides SLIM (send, A2A, MCP, and later OTLP and HITL) takes its bytes from here and
never imports ``slim_bindings`` itself. The substrate knows no framing: a stream carries whole messages,
one ``asend`` per message and one ``areceive`` per message.

========================  =====================================================================
``SlimPeer``              one app on the node. ``astart`` / ``astop`` run on the SLIM loop.
``SlimPeer.aopen(peer)``  a ``SlimStream`` to a named peer (route, session, bounded retries)
``SlimPeer.aaccept(t)``   the next ``SlimStream`` a peer opened to this app, or an idle timeout
``SlimStream.asend(b)``   publish one message, at most ``max_message_size`` bytes
``SlimStream.areceive(t)``  the next message, a ``SlimFrame``; ``idle_timeout`` after ``t`` seconds
``SlimStream.aclose()``   close the session; a second call does nothing
========================  =====================================================================

Every method is a coroutine a caller on any event loop can await: the call runs on the SLIM loop, the one loop
slim-bindings allows, and waits at most its timeout plus the I/O margin. Errors are ``AgentCommError``
(``SlimBindingError`` for what the bindings raised, with a fixed message).
"""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

from mas.library.standard.lib.comm.payload import MAX_MESSAGE_SIZE
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

from library_ioa.plugins.slim.actor import SlimBindingError, binding_failure, raise_clean
from library_ioa.plugins.slim.names import slim_app_triple
from library_ioa.plugins.slim.service import SlimService

# Routing and session retries of a point-to-point session, as the link has always used.
OPEN_RETRIES = 5
OPEN_INTERVAL_S = 1.0


class FrameTooLarge(AgentCommError):
    """A message is over the peer's ``max_message_size``."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"slim message is over the {limit} byte limit")


class SlimFrame(NamedTuple):
    """One received message: its bytes and the name of the app that sent it (empty when the node gives none)."""

    payload: bytes
    source: str


class SlimStream:
    """A duplex message stream over one point-to-point SLIM session. Made by ``SlimPeer``; never built directly."""

    def __init__(self, peer: SlimPeer, session: Any, *, initiator: bool) -> None:
        self._peer = peer
        self.session = session
        self.closed = False
        # The answering end of a session replies to the last message it received (the node routes by its context).
        self._initiator = initiator
        self._reply_to: Any = None

    def __repr__(self) -> str:
        return f"SlimStream(closed={self.closed})"

    async def asend(self, data: bytes) -> None:
        """Publish one message and wait until the node took it."""
        if self.closed:
            raise AgentCommError("slim stream is closed")
        peer = self._peer
        if len(data) > peer.max_message_size:
            raise FrameTooLarge(peer.max_message_size)

        if not self._initiator and self._reply_to is None:
            raise AgentCommError("slim stream has no message to answer yet")

        async def publish() -> None:
            if self._initiator:
                handle = await self.session.publish_async(data, None, None)
            else:
                handle = await self.session.publish_to_async(self._reply_to, data, None, None)
            await handle.wait_async()

        await peer.run(publish(), timeout=peer.actor.timeout_s * 4)

    async def areceive(self, timeout: float) -> SlimFrame:
        """The next message; ``SlimBindingError`` of kind ``idle_timeout`` when none comes within ``timeout`` s."""
        if self.closed:
            raise AgentCommError("slim stream is closed")
        peer = self._peer
        frame = await peer.run(
            self.session.get_message_async(timeout=datetime.timedelta(seconds=timeout)),
            timeout=timeout + peer.actor.timeout_s * 2,
        )
        if len(frame.payload) > peer.max_message_size:
            raise FrameTooLarge(peer.max_message_size)
        self._reply_to = frame.context
        return SlimFrame(bytes(frame.payload), str(frame.context.source_name or ""))

    async def aclose(self) -> None:
        """Close the session on the node. Safe to call twice, and after the peer stopped."""
        if self.closed:
            return
        self.closed = True
        peer = self._peer
        if peer.app is None or not peer.actor.running:
            return
        try:
            await peer.run(self._delete(peer.app), timeout=peer.actor.timeout_s * 4)
        except AgentCommError:
            return

    async def _delete(self, app: Any) -> None:
        handle = await app.delete_session_async(self.session)
        await handle.wait_async()


class SlimPeer:
    """One app on a SLIM node, named ``<org>/<ns>/<service>.<local id>``, over the stack's shared ``SlimService``.

    The service owns the node connection and the loop. A peer opens its own connection and app on it.
    ``max_message_size`` bounds every message a stream of this peer sends or receives.
    """

    def __init__(self, service: SlimService, *, name: str, max_message_size: int | None = None) -> None:
        self.service = service
        self.name = str(name)
        self.actor = service.actor
        self.max_message_size = int(max_message_size or service.max_message_size or MAX_MESSAGE_SIZE)
        self.app: Any = None
        self.conn_id: Any = None
        self.instance_id = ""
        self.bindings: Any = None
        self.node: Any = None

    def __repr__(self) -> str:
        return f"SlimPeer(name={self.name!r})"

    async def run(self, coro: Any, *, timeout: float) -> Any:
        """Run ``coro`` on the SLIM loop and wait at most ``timeout`` seconds, from any loop."""
        return await self.actor.asubmit(coro, timeout=timeout)

    def start(self) -> None:
        """Start the service and this peer, from a thread that is not the SLIM loop (a sync caller)."""
        self.service.start()
        self.actor.submit(self.astart())

    def stop(self) -> None:
        """Stop this peer, from a thread that is not the SLIM loop. The service stays up."""
        if self.actor.running:
            try:
                self.actor.submit(self.astop())
            except AgentCommError:
                return

    async def astart(
        self, *, also: Sequence[tuple[str, str, str]] = (), admit: Callable[[str], bool] | None = None
    ) -> None:
        """Connect to the node, create the app and subscribe its name (and the ``also`` three-part names).

        The service's mode authenticates the app; ``admit`` is the check of who may connect that the stack above gave.

        A start that fails half way closes its connection. Runs on the SLIM loop.
        """
        if self.app is not None:
            return
        actor = self.actor
        sb = actor.bindings
        if sb is None:
            raise AgentCommError("slim link is not connected")
        node, conn_id = await actor.open_connection(self.name)
        try:
            org, ns, third = slim_app_triple(self.name)
            try:
                app = await self.service.create_app(sb, node, sb.Name(org, ns, third), admit)
            except AgentCommError:
                raise
            except Exception as exc:
                raise_clean(binding_failure(exc, sb))
            instance = str(app.id())
            for triple in ((org, ns, third), *also):
                await app.subscribe_async(sb.Name.new_with_id(*triple, id=instance), conn_id)
            await asyncio.sleep(actor.SUBSCRIBE_SETTLE_S)
        except BaseException:
            actor.close_connection(node, conn_id)
            raise
        self.bindings, self.app, self.conn_id, self.instance_id = sb, app, conn_id, instance
        self.node = node

    async def astop(self) -> None:
        """Close the app's connection. Streams it opened are closed by their owners first. Runs on the SLIM loop."""
        node, conn_id = self.node, self.conn_id
        self.app = self.conn_id = self.node = None
        if node is not None:
            self.actor.close_connection(node, conn_id)

    def name_of(self, peer: str) -> Any:
        """The SLIM name of ``peer``, a three-part ``org/ns/app`` string."""
        parts = [p for p in str(peer).split("/") if p]
        if len(parts) != 3 or self.bindings is None:
            raise AgentCommError(f"SLIM peer must be a three-part org/ns/name, got {peer!r}")
        return self.bindings.Name(*parts)

    async def aopen(self, peer: Any, *, label: str = "") -> SlimStream:
        """A stream to ``peer``: a three-part name string, or a ``slim_bindings.Name``.

        Sets the route, waits for the node to propagate it, and opens a point-to-point session. A peer that never
        answers is ``AgentCommError("no peer answers to <label>")``.
        """
        app = self._need_app()
        dest = self.name_of(peer) if isinstance(peer, str) else peer
        actor, sb = self.actor, self.bindings
        wait = actor.timeout_s * 2 + OPEN_RETRIES * OPEN_INTERVAL_S + actor.ROUTE_SETTLE_S
        await self.run(self._route(app, dest), timeout=actor.timeout_s * 4 + actor.ROUTE_SETTLE_S)
        cfg = sb.SessionConfig(
            session_type=sb.SessionType.POINT_TO_POINT,
            max_retries=OPEN_RETRIES,
            interval=datetime.timedelta(seconds=OPEN_INTERVAL_S),
            metadata={},
            mls_settings=None,
        )
        try:
            session = await self.run(self._create(app, cfg, dest), timeout=wait)
        except SlimBindingError as exc:
            if exc.kind == "retries_exhausted":
                raise AgentCommError(f"no peer answers to {label or peer!r}") from exc
            raise
        return SlimStream(self, session, initiator=True)

    async def aaccept(self, timeout: float) -> SlimStream:
        """The next stream a peer opened to this app. ``SlimBindingError`` kind ``idle_timeout`` after ``timeout`` s."""
        app = self._need_app()
        session = await self.run(
            app.listen_for_session_async(timeout=datetime.timedelta(seconds=timeout)),
            timeout=timeout + self.actor.timeout_s * 2,
        )
        return SlimStream(self, session, initiator=False)

    def _need_app(self) -> Any:
        if self.app is None:
            raise AgentCommError("slim link is not started")
        return self.app

    async def _route(self, app: Any, dest: Any) -> None:
        await app.set_route_async(dest, self.conn_id)
        await asyncio.sleep(self.actor.ROUTE_SETTLE_S)

    @staticmethod
    async def _create(app: Any, cfg: Any, dest: Any) -> Any:
        ctx = await app.create_session_async(cfg, dest)
        await ctx.completion.wait_async()
        return ctx.session


__all__ = ["FrameTooLarge", "OPEN_INTERVAL_S", "OPEN_RETRIES", "SlimFrame", "SlimPeer", "SlimStream"]
