#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Inbound listen loop and request handler for a SLIM link."""

from __future__ import annotations

import asyncio
import contextvars
import datetime
import json
import logging
from collections.abc import Mapping
from typing import Any

from mas.library.standard.lib.comm.headers import bound_headers
from mas.library.standard.lib.comm.payload import PUBLISH_INTENT, inbound_payload, strip_peer_label
from mas.library.standard.lib.stack import StackError
from mas.library.standard.lib.stack.agent_comm import inbound_envelope
from mas.runtime.aio import acall
from mas.runtime.contracts.agent_comm import AgentCommError, bound_inbound
from mas.runtime.driver.tables import Driven

from library_ioa.plugins.slim import machines
from library_ioa.plugins.slim.actor import MAX_READ_ERRORS, SlimBindingError

# When a link drops its connection after read failures in a row is the machine ``slim_link``; the link holds the count
# and the flag as attributes (``_read_errors``, ``_need_reconnect``) and the machine says what changes; E-SLIM calls
# ``close_connection`` of the link when the table asks to drop the connection.
_LINK = Driven(machines.LINK, machines.TABLE)
_LIMIT = _LINK.machine.params_for(limit=MAX_READ_ERRORS)

logger = logging.getLogger(__name__)
# What a peer sees when a request or a reply could not be handled. It never carries the failure's text.
HANDLER_ERROR = "peer handler failed"
# A connect-only link: this process does not serve the agent, so a request that reaches it is refused.
NOT_SERVED = "the agent is not served on this link"
# A frame is the task plus its envelope (headers, ids); the task alone is capped by max_message_size.
ENVELOPE_SLACK = 64 * 1024
# Inbound requests a link serves at once. A reader that has this many in flight stops reading, so a peer
# that sends faster than the agent answers waits on the node instead of filling this process.
MAX_INFLIGHT_FRAMES = 32
# The link whose handler is running on this thread; ``stop()`` from that handler waits for the reply to go out.
HANDLING_LINK: contextvars.ContextVar[Any] = contextvars.ContextVar("slim_handling_link", default=None)


class SlimInbound:
    """Listen, drain, and dispatch inbound SLIM frames onto the link."""

    _host: Any = None  # the session's inbox host; a link made without one builds its own on the first request
    session: str = ""

    def _link(self, event: str) -> str:
        """One step of ``slim_link`` from the link's count and flag; the link takes the new ones; returns its output."""
        state = (self._read_errors, "yes" if self._need_reconnect else "no")
        nxt, out, _ = _LINK.fire(state, event, self, _LIMIT, keep=self._keep_link)
        self._keep_link(nxt)
        return out

    def _keep_link(self, state: tuple) -> None:
        self._read_errors, flag = state
        self._need_reconnect = flag == "yes"

    async def _on_inbound(self, msg: Any) -> bytes | None:
        token = HANDLING_LINK.set(self)
        try:
            return await self._dispatch_inbound(msg)
        finally:
            HANDLING_LINK.reset(token)

    async def _dispatch_inbound(self, msg: Any) -> bytes | None:
        raw = msg.payload if isinstance(msg.payload, (bytes, bytearray)) else str(msg.payload).encode("utf-8")
        if len(raw) > self.max_message_size + ENVELOPE_SLACK:
            logger.warning("slim inbound frame of %d bytes exceeds the size limit", len(raw))
            return json.dumps({"kind": "error", "error": HANDLER_ERROR}).encode("utf-8")
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            logger.exception("slim inbound frame is not JSON")
            return json.dumps({"kind": "error", "error": HANDLER_ERROR}).encode("utf-8")
        if not isinstance(envelope, dict):
            logger.warning("slim inbound frame is not an object")
            return json.dumps({"kind": "error", "error": HANDLER_ERROR}).encode("utf-8")
        sender = _sender_id(msg.context.source_name, self._actor)
        headers = dict(envelope.get("headers") or {})
        kind = str(envelope.get("kind") or "message")
        session = str(envelope.get("session") or "")
        fields = dict(envelope.get("fields") or {})
        message_id = str(envelope.get("id") or "")
        if kind == "request":
            intent = str(envelope.get("intent") or "task")
            from library_ioa.plugins.slim.hooks import (
                call_key,
                emit_completed,
                emit_error,
                emit_received,
                hooks_enabled,
            )

            announce = hooks_enabled()
            key = call_key(str(envelope.get("context_id") or ""), envelope.get("correlation_id")) if announce else ""
            if announce:
                emit_received(
                    source=sender, target=self.name, key=key, traceparent=str(headers.get("traceparent") or "")
                )
            try:
                with (
                    bound_headers(headers),
                    bound_inbound(sender=sender, intent=intent, session=session, id=message_id, fields=fields),
                ):
                    request = {
                        "task": inbound_payload(
                            strip_peer_label(str(envelope.get("task") or "")), sender=sender, intent=intent
                        ),
                        "sender": sender,
                        "correlation_id": int(envelope.get("correlation_id") or 0),
                        "caller_call_id": str(envelope.get("caller_call_id") or ""),
                        "context_id": str(envelope.get("context_id") or ""),
                        "session": session,
                        "fields": fields,
                    }
                    handler = self._serve_handler
                    if handler is None and self._run_turn is None:
                        # a link this session only sends on (connect): its agent is not served here
                        logger.warning("slim request for %s refused: %s", self.name, NOT_SERVED)
                        return json.dumps({"kind": "error", "error": NOT_SERVED}).encode("utf-8")
                    if handler is None:
                        reply = await self._handle_request(**request)
                    else:  # a layer above decodes the request (a stack's inbound chain)
                        reply = str(
                            await acall(
                                handler,
                                inbound_envelope(**request, intent=intent, headers=headers),
                            )
                        )
                if announce:
                    emit_completed(side="server", source=sender, target=self.name, key=key)
                return json.dumps({"kind": "reply", "task": reply}).encode("utf-8")
            except StackError as exc:
                if announce:
                    emit_error(side="server", key=key, source=sender, target=self.name, error_type=type(exc).__name__)
                if "no turn to serve" in str(exc):
                    return json.dumps({"kind": "error", "error": NOT_SERVED}).encode("utf-8")
                logger.exception("slim inbound handler failed")
                return json.dumps({"kind": "error", "error": HANDLER_ERROR}).encode("utf-8")
            except Exception as exc:
                if announce:
                    emit_error(side="server", key=key, source=sender, target=self.name, error_type=type(exc).__name__)
                logger.exception("slim inbound handler failed")
                return json.dumps({"kind": "error", "error": HANDLER_ERROR}).encode("utf-8")
        to = envelope.get("to")
        if to and str(to) not in {self.agent_id, self.name} and self._full(str(to)) != self.name:
            return None
        message = {
            "sender": sender,
            "channel": envelope.get("channel") or "",
            "kind": kind,
            "payload": inbound_payload(
                strip_peer_label(str(envelope.get("payload") or "")), sender=sender, intent=PUBLISH_INTENT
            ),
            "headers": headers,
            "to": envelope.get("to"),
        }
        with bound_headers(headers):
            for cb in list(self._subscribers):
                cb(message)
        self._bridge_group_message(message, session=session, fields=fields, mid=message_id)
        return None

    def _inbox_host(self) -> Any:
        """The inbox host of this link's agent: the one it was given, else one built on its turn function."""
        host = self._host
        if host is None and self._run_turn is not None:
            from mas.library.standard.lib.comm.receive_host import ensure_receive_host

            def turn(*args: Any) -> Any:  # looked up per call: the link's turn function may be replaced
                return self._run_turn(*args)

            host = ensure_receive_host(None, turn, session=self.session)
            self._host = host
        return host

    def _count_sent(self) -> None:
        host = self._inbox_host()
        if host is not None:
            host.note_sent()

    def _bridge_group_message(
        self, message: dict[str, Any], *, session: str, fields: Mapping[str, str], mid: str
    ) -> None:
        """A channel message also enters this agent's inbox, so a queueing receive API sees group traffic."""
        host = self._inbox_host()
        if host is None or not self.local_agent_id:
            return
        from mas.library.standard.lib.comm.message import message_envelope

        host.note_received()
        env, _ignored = message_envelope(
            sender=str(message["sender"]),
            recipient=str(self.local_agent_id),
            body=str(message["payload"]),
            session=session or self.session or "session",
            intent=PUBLISH_INTENT,
            channel=str(message["channel"]),
            headers=message["headers"],
            fields=fields,
            message_id=mid,
        )
        task = asyncio.ensure_future(host.aput(env))
        self._bridged.add(task)
        task.add_done_callback(self._bridged.discard)
        task.add_done_callback(_log_bridge_failure)

    async def _handle_request(
        self,
        task: str,
        *,
        sender: str,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        session: str = "",
        fields: Mapping[str, str] | None = None,
    ) -> str:
        host = self._inbox_host()
        if host is not None:
            host.note_received()
            from mas.library.standard.lib.comm.headers import get_headers
            from mas.library.standard.lib.comm.message import message_envelope
            from mas.runtime.contracts.agent_comm import current_session, inbound_send

            rec = inbound_send()
            env, _ignored = message_envelope(
                sender=sender,
                recipient=str(self.local_agent_id),
                body=task,
                session=session or (rec.session if rec else "") or current_session() or self.session or "session",
                intent=(rec.intent if rec else "") or "task",
                headers=get_headers(),
                fields=fields or (rec.fields if rec else None),
                message_id=rec.id if rec else "",
            )
            return await host.aput(
                env,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
                context_id=context_id,
            )
        return await acall(self._run_turn, self.local_agent_id, task, correlation_id, caller_call_id, context_id)

    async def _aadopt_pending(self) -> None:
        while True:
            try:
                session = await self._call(self._app.listen_for_session_async(timeout=datetime.timedelta(seconds=0)))
            except AgentCommError:
                return
            self._adopt_session(session)

    def _adopt_session(self, session: Any) -> None:
        if session is None:
            return
        channel = session.metadata().get("channel")
        if channel:
            self._groups.setdefault(str(channel), session)

    async def _inbound_loop(self) -> None:
        timeout = self._timeout
        try:
            while not self._stopped:
                if self._need_reconnect or self._app is None:
                    try:
                        await self._areconnect()
                    except Exception:
                        logger.exception("slim reconnect failed")
                        await _async_sleep(_backoff_s(self.timeout_s, self._read_errors or 1))
                    continue
                try:
                    session = await self._call(self._app.listen_for_session_async(timeout=timeout))
                except AgentCommError as exc:
                    if self._stopped:
                        return
                    if self._need_reconnect or self._app is None:
                        continue
                    if _is_session_gone(exc):
                        return
                    if _is_idle_timeout(exc):
                        self._link("read_ok")
                        continue
                    self._note_read_error()
                    logger.exception("slim listen failed")
                    await _async_sleep(_backoff_s(self.timeout_s, self._read_errors))
                    continue
                except asyncio.CancelledError:
                    return
                self._link("read_ok")
                if session.is_initiator():
                    continue
                self._adopt_session(session)
                reader = asyncio.create_task(self._drain_session(session))
                self._readers.append(reader)
                reader.add_done_callback(self._forget_reader)
        finally:
            self._listening = False
            readers = list(self._readers)
            self._readers.clear()
            for task in readers:
                task.cancel()
            if readers:
                await asyncio.gather(*readers, return_exceptions=True)

    async def _drain_session(self, session: Any) -> None:
        timeout = self._timeout
        lock = asyncio.Lock()
        while not self._stopped:
            try:
                msg = await self._call(session.get_message_async(timeout=timeout))
            except AgentCommError as exc:
                if self._stopped or _is_session_gone(exc):
                    return
                if _is_idle_timeout(exc):
                    self._link("read_ok")
                    continue
                self._note_read_error()
                logger.exception("slim inbound read failed")
                if self._need_reconnect:
                    return
                await _async_sleep(_backoff_s(self.timeout_s, self._read_errors))
                continue
            except asyncio.CancelledError:
                return
            self._link("read_ok")
            # A handler runs a whole turn and may send to another agent, so each frame is served by its own
            # task and a worker thread: on this loop a handler would freeze every agent of the process and
            # could not wait for a reply. The lock keeps one session's frames in order.
            await self._inflight.acquire()
            frame = asyncio.create_task(self._serve_frame(session, msg, lock))
            self._frames.add(frame)
            frame.add_done_callback(self._frames.discard)
            frame.add_done_callback(lambda _task: self._inflight.release())

    def _forget_reader(self, task: asyncio.Task[None]) -> None:
        """A finished session's reader is dropped, so a long-lived link does not keep one per session."""
        try:
            self._readers.remove(task)
        except ValueError:
            pass

    async def _serve_frame(self, session: Any, msg: Any, lock: asyncio.Lock) -> None:
        async with lock:
            try:
                reply = await self._on_inbound(msg)
            except Exception:
                logger.exception("slim inbound frame failed")
                reply = json.dumps({"kind": "error", "error": HANDLER_ERROR}).encode("utf-8")
            if reply is not None:
                try:
                    await self._wait_handle(session.publish_to_async(msg.context, reply, None, None))
                except AgentCommError:
                    logger.exception("slim inbound reply failed")
        if self._stop_deferred:  # the handler asked to stop this link: do it once its reply is out
            self._stop_deferred = False
            await self._astop()

    def _note_read_error(self) -> None:
        self._link("read_failed")

    def close_connection(self) -> None:
        """E-SLIM: the ``close_connection`` command of ``slim_link`` (a closed connection stays closed)."""
        logger.warning("slim dropping the connection after %s read failures", MAX_READ_ERRORS)
        service, conn_id = self._service, self._conn_id
        if service is None:
            return
        self._service = None
        self._conn_id = None
        self._actor.close_connection(service, conn_id)

    def _start_listen_thread(self) -> None:
        if self._listening or self._inbound_claimed:
            return
        self._listening = True
        self._actor.spawn(self._inbound_loop())


async def _async_sleep(delay: float) -> None:
    await asyncio.sleep(delay)


def _backoff_s(timeout_s: float, errors: int = 1) -> float:
    cap = max(0.05, min(float(timeout_s), 0.25))
    return min(cap, 0.05 * (2 ** max(int(errors) - 1, 0)))


def _sender_id(source: Any, actor: Any) -> str:
    """The sending agent of a frame: its instance id (``Name.id()``), else the last part of its name."""
    ident = str(source.id() or "")
    if ident in {"", "NULL_COMPONENT"}:
        ident = str(source or "").rsplit("/", 1)[-1]
    return actor.agent_of(ident) or ident


def _is_idle_timeout(exc: BaseException) -> bool:
    """True when a read only found nothing in time (the binding's ``Timeout``, or one of its idle-read messages).

    Any other failure, a connect or handshake timeout included, counts toward ``MAX_READ_ERRORS``.
    """
    return isinstance(exc, SlimBindingError) and exc.kind == "idle_timeout"


def _is_session_gone(exc: BaseException) -> bool:
    return isinstance(exc, SlimBindingError) and exc.kind == "session_closed"


def _log_bridge_failure(task: "asyncio.Future[Any]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("slim channel message was not delivered to the inbox: %s", task.exception())
