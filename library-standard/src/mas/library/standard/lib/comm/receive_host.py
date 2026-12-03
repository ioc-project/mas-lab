#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Host of the agent inbox: queue, envelope checks, and the receive API plugin.

The receive API plugin (when one is named) runs after these checks. The host
enforces I1 to I6 whatever the plugin does.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from typing import Any

from mas.library.standard.lib.comm.headers import _bound_validated, merge_headers
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.message import bound_envelope
from mas.library.standard.lib.comm.payload import MAX_MESSAGE_SIZE
from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
from mas.runtime.aio import await_on_loop, new_thread
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, Declined, PeerBusy, bound_wait_path
from mas.runtime.boundary.receive_api import (
    AgentView,
    Decision,
    Envelope,
    InboxView,
    ReceiveApi,
    split_fields,
)
from mas.runtime.schema.transport import (
    INTERNAL,
    MESSAGE_COMPLETED,
    MESSAGE_RECEIVED,
    MESSAGE_SENT,
    SOURCE_HOOK,
    TransportEvent,
)
from mas.runtime.state.fields import PluginState, Stateful, state_field
from mas.runtime.state.registry import plugin_map_name
from mas.runtime.transport.emit import emit_transport, is_enabled

WHEN_BUSY = frozenset({"queue", "busy", "inject", "drop"})
FIELD_COUNT = 32
FIELD_KEY = 128
FIELD_VALUE = 4096
SEEN_LIMIT = 4096  # resend ids kept per host
HOPS = "x-forward-hops"
FORWARD_LIMIT = 8  # hops of one message across receive APIs
FAILURE_NOTICE = "x-mas-failure"  # headers of the inform that tells a sender its queued message failed
MAX_CHAIN = 32  # turns one inside the other, or one started by the last, along one chain of messages
_CALLER_INTENTS = frozenset({"", "task", "ask"})
EVENT_LIMIT = 4096
logger = logging.getLogger(__name__)

# The event loop a call to ``aput`` came from: that call's turn is awaited there, not on another caller's loop.
_CALLER_LOOP: contextvars.ContextVar[asyncio.AbstractEventLoop | None] = contextvars.ContextVar(
    "mas_inbox_caller_loop", default=None
)


def _wakes_on_enqueue(plugin: ReceiveApi) -> bool:
    return bool(getattr(plugin, "wakes_on_enqueue", False))


def bind_host_loop(host: Any) -> None:
    binder = getattr(host, "bind_loop", None)
    if callable(binder):
        binder()


def ensure_receive_host(host: Any, run_turn: Callable[..., Any] | None, *, session: str = "") -> Any:
    """One inbox path. A forgotten ``host=`` still queues; it does not skip to ``run_turn``.

    A link bound to one ``session`` refuses messages of any other (I3); with none it serves any (a server)."""
    if host is not None:
        return host
    if run_turn is None:
        return None
    from mas.runtime.registry import get_registry

    try:
        plugin = get_registry().create("receive_api", binding={"type": "on-delegation", "params": {}})
    except KeyError:
        plugin = OnDelegation()
    return ReceiveHost(
        SessionTurnMailbox(),
        open_sessions={session} if session else None,
        server=not session,
        send=run_turn,
        plugin=plugin,
    )


class SessionRefused(AgentCommError):
    """The envelope's session is not one of this host's open sessions."""

    def __init__(self, session: str) -> None:
        super().__init__(f"session {session!r} is not open")
        self.session = session


@dataclass(frozen=True)
class EnvelopeCheck:
    """What the host decided about one envelope, before any plugin runs."""

    envelope: Envelope
    ignored_fields: tuple[str, ...] = ()


@dataclass
class InboxEvent:
    """One host decision: put, drop, refuse, take, or deliver."""

    kind: str
    id: str = ""
    session: str = ""
    sender: str = ""
    recipient: str = ""
    channel: str = ""
    depth: int = 0
    plugin: str = ""


@dataclass
class InboxCounts:
    """I2: every put ends as delivered, dropped, refused, or still pending."""

    enqueued: int = 0
    delivered: int = 0
    dropped: int = 0
    refused: int = 0
    sent: int = 0  # messages this host's links put on a transport
    received: int = 0  # messages that reached this host from a transport

    @property
    def pending(self) -> int:
        return self.enqueued - self.delivered - self.dropped - self.refused


def run_once(
    seen: OrderedDict[Any, Future[Any]],
    lock: threading.Lock,
    key: Any,
    run: Callable[[], Any],
    *,
    on_duplicate: Callable[[], None] | None = None,
) -> Any:
    """Run ``run`` for a key not seen yet; a repeat of the key waits for and returns the first result.

    ``seen`` keeps the last ``SEEN_LIMIT`` keys. A run that raised is forgotten, so a retry runs."""
    with lock:
        prior = seen.get(key)
        if prior is None:
            mine: Future[Any] = Future()
            seen[key] = mine
            while len(seen) > SEEN_LIMIT:
                seen.popitem(last=False)
    if prior is not None:
        if on_duplicate is not None:
            on_duplicate()
        return prior.result()
    try:
        result = run()
    except BaseException as exc:
        with lock:
            seen.pop(key, None)
        mine.set_exception(exc)
        raise
    mine.set_result(result)
    return result


def check_session(env: Envelope, *, open_sessions: Collection[str], server: bool = False) -> None:
    """I3. Refuse unless ``env.session`` is open. A server may open a new conversation."""
    if env.session in open_sessions:
        return
    if server:
        return
    raise SessionRefused(env.session)


def admit_envelope(
    env: Envelope,
    *,
    sender: str,
    recipient: str,
    session: str,
    open_sessions: Collection[str],
    server: bool = False,
) -> EnvelopeCheck:
    """I3 then I4. Link-set attributes win; reserved names in ``fields`` are dropped."""
    kept, ignored = split_fields(env.fields)
    stamped = replace(
        env,
        session=str(session),
        sender=str(sender),
        recipient=str(recipient),
        fields=kept,
    )
    check_session(stamped, open_sessions=open_sessions, server=server)
    return EnvelopeCheck(envelope=stamped, ignored_fields=ignored)


def _field_bounds(fields: Any) -> None:
    items = dict(fields or {})
    if len(items) > FIELD_COUNT:
        raise AgentCommError("too many fields")
    for key, value in items.items():
        if len(str(key)) > FIELD_KEY or len(str(value)) > FIELD_VALUE:
            raise AgentCommError("a field name or value is too long")


Wire = dict[str, str | int | float | None | dict[str, str]]


@dataclass
class _InboxRow:
    agent: str = ""
    session: str = ""
    items: list[Wire] = field(default_factory=list)


@dataclass
class InboxState(PluginState):
    """Pending envelopes of every inbox this host owns, filled at checkpoint time."""

    origin: str = state_field("")
    queues: dict[str, _InboxRow] = state_field(default_factory=dict)
    host: Any = field(default=None, repr=False, compare=False)
    own_origin: str = field(default_factory=lambda: uuid.uuid4().hex, repr=False, compare=False)

    def before_snapshot(self) -> None:
        host = self.host
        self.origin = self.own_origin
        dumped: dict[str, _InboxRow] = {}
        for agent_id, session_id in host.mailbox.queue.keys():
            dumped[f"{agent_id}\t{session_id}"] = _InboxRow(
                agent=str(agent_id),
                session=str(session_id),
                items=[
                    _wire(item.envelope)
                    for item in host.mailbox.queue.pending(session_id, agent_id=agent_id)
                    if item.envelope is not None
                ],
            )
        self.queues = dumped

    def after_restore(self) -> None:
        if self.origin == self.own_origin:
            return  # a backtrack inside the process: messages are outside events, the live inbox stays as it is
        host = self.host
        for row in self.queues.values():
            host.restore(row.session, row.agent, row.items)


class ReceiveHost(Stateful):
    """Owns the inbox. Links call ``put``; this host starts the turn through the mailbox."""

    plugin_id = "receive_api"

    def __init__(
        self,
        mailbox: SessionTurnMailbox,
        *,
        open_sessions: Collection[str] | None = None,
        server: bool = False,
        plugin: ReceiveApi | None = None,
        send: Callable[..., Any] | None = None,
        forward: Callable[..., Any] | None = None,
    ) -> None:
        self.mailbox = mailbox
        self.open_sessions: set[str] = set(open_sessions or ())
        self.server = server
        self.plugin: ReceiveApi = plugin or OnDelegation()
        self.fallback_session = ""
        self._plugins: dict[str, ReceiveApi] = {}
        self._send = send
        self._forward = forward
        self._runs: dict[tuple[str, str], Callable[[str], Any]] = {}
        self._waiting: dict[str, list[str]] = {}
        self._seen: OrderedDict[tuple[str, str, str, str], Future[Any]] = OrderedDict()
        self._inflight: dict[tuple[str, str], int] = {}
        self._turns: dict[tuple[str, str], int] = {}
        self._steer: Callable[[str, str, str], Any] | None = None
        self._wakers: dict[tuple[str, str], asyncio.Event] = {}
        self._workers: dict[tuple[str, str], Any] = {}
        self._worker_loop: asyncio.AbstractEventLoop | None = None
        self._worker_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.events: deque[InboxEvent] = deque(maxlen=EVENT_LIMIT)
        self.counts = InboxCounts()
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.state = InboxState(host=self)

    def declare_state(self, registry: Any, *, agent_id: str = "") -> None:
        """Keep pending envelopes in the session's checkpoints."""
        self.declare_into(
            registry,
            name=plugin_map_name("receive_api", agent_id=agent_id or "inbox"),
            owner="ReceiveHost",
            kind="receive_api",
        )

    def bind(self, agent_id: str, session: str, run: Callable[[str], Any]) -> None:
        """The function that runs one dequeued turn of ``agent_id`` in ``session``."""
        self._runs[(str(agent_id), str(session))] = run
        self.open_sessions.add(str(session))

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """The loop a waiting send uses when the turn itself is async."""
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
        self._loop = loop

    def view(self, agent_id: str, session: str) -> InboxView:
        now = time.time()
        pending = tuple(
            item.envelope
            for item in self.mailbox.queue.pending(session, agent_id=agent_id)
            if item.envelope is not None
        )
        oldest = min((now - env.sent_at for env in pending), default=0.0)
        return InboxView(depth=len(pending), oldest_age_s=max(oldest, 0.0), pending=pending)

    def note_sent(self) -> None:
        """A link put one message on a transport (to another process)."""
        with self._lock:
            self.counts.sent += 1

    def note_received(self) -> None:
        """A message reached this host from a transport (from another process)."""
        with self._lock:
            self.counts.received += 1

    def stats(self) -> dict[str, Any]:
        """What a coordinator needs to decide, across hosts, that the system is quiet."""
        with self._lock:
            return {
                "quiet": not self._inflight and self.counts.pending == 0,
                "sent": self.counts.sent,
                "received": self.counts.received,
            }

    def put(
        self,
        env: Envelope,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> Any:
        """Admit, enqueue, and either wait for the turn or leave the message pending.

        A message with an id this host already took (same session, sender, recipient and id: a resend) is not
        delivered again. It gets the first one's result: the reply of a call, or the acknowledgement of an
        asynchronous message, waiting for it when the first is still running. A message that failed is
        forgotten, so a retry runs."""
        if not env.id:
            return self._put(env, correlation_id, caller_call_id, context_id)
        return run_once(
            self._seen,
            self._lock,
            (env.session, env.sender, env.recipient, env.id),
            lambda: self._put(env, correlation_id, caller_call_id, context_id),
            on_duplicate=lambda: self._event("duplicate", env),
        )

    def _put(self, env: Envelope, correlation_id: int, caller_call_id: str, context_id: str) -> Any:
        self.bind_loop()
        checked = admit_envelope(
            env,
            sender=env.sender,
            recipient=env.recipient,
            session=env.session,
            open_sessions=self.open_sessions,
            server=self.server,
        )
        env = checked.envelope
        self._event("put", env)
        if env.recipient in env.wait_path and env.intent in _CALLER_INTENTS:
            # the sender's turn waits, through other agents, on this one: a call here could never be answered
            self._refuse(env)
            raise AgentCommError(f"circular wait: {env.recipient} is waiting for {env.sender}")
        if checked.ignored_fields:
            self._event("ignored_fields", env)
        plugin = self.plugin_for(env.recipient)
        chain = int(getattr(plugin, "max_chain", MAX_CHAIN) or MAX_CHAIN)
        depth = max(len(env.wait_path), int(env.headers.get(FAILURE_NOTICE) or 0))
        if depth >= chain:
            # each message started a turn that sent the next: nothing waits, so nothing else would end an echo
            self._refuse(env)
            raise AgentCommError(f"message chain longer than {chain} turns: {' > '.join(env.wait_path[-4:])}")
        try:
            self._bounds(env, plugin)
        except AgentCommError:
            self._refuse(env)
            raise
        sender, recipient, session, mid, sent_at = env.sender, env.recipient, env.session, env.id, env.sent_at
        view = self.view(env.recipient, env.session)
        key = (env.recipient, env.session)
        with self._lock:
            busy = key in self._inflight
            agent = AgentView(status="running" if busy else "idle", turn_count=self._turns.get(key, 0))
            decision = plugin.decide(env, view, agent)
            if decision.action == "steer" and not (busy and self._steer is not None):
                decision = Decision("start")  # no running turn to steer here: the message takes a turn of its own
            starts = decision.action == "start"
            if starts:
                self._inflight[key] = self._inflight.get(key, 0) + 1
        env = replace(env, sender=sender, recipient=recipient, session=session, id=mid, sent_at=sent_at)
        if decision.action == "drop":
            self._drop(env)
            return "dropped"
        if decision.action == "decline":
            self._refuse(env)
            if decision.reason == "busy":
                raise PeerBusy(env.recipient)
            raise Declined(decision.reason or "declined")
        if decision.action == "forward":
            return self._forward_to(decision.address, env, correlation_id, caller_call_id, context_id)
        try:
            dropped = self._apply_overflow(env, plugin)
        except Exception:
            if starts:
                self._leave(key)
            raise
        if dropped is not None:
            if starts:
                self._leave(key)
            return dropped
        if decision.action == "steer":
            self._inject(env)
            return "injected"
        if decision.action == "queue":
            self._enqueue_only(
                env, decision.at, correlation_id=correlation_id, caller_call_id=caller_call_id, context_id=context_id
            )
            self._wake(env.recipient, env.session)
            return env.id
        if decision.action == "start" and decision.context:
            context_id = decision.context
        calls = env.intent in {"task", "ask", "inform"}
        if calls and not self._wait_on(env.sender, env.recipient):
            self._leave(key)
            self._refuse(env)
            raise AgentCommError(f"circular wait: {env.recipient} is waiting for {env.sender}")
        try:
            result = self._submit(env, plugin, key, correlation_id, caller_call_id, context_id)
        except Exception:
            self.counts.refused += 1
            self._event("refuse", env)
            raise
        finally:
            if calls:
                self._stop_waiting(env.sender, env.recipient)
            self._leave(key)
            self._wake(env.recipient, env.session)
        self.counts.delivered += 1
        self._event("deliver", env)
        return result

    async def aput(
        self,
        env: Envelope,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> Any:
        """``put`` from async code. It blocks for a whole turn, so it gets a thread of its own: the process's
        shared sync worker must stay free for the nested send that turn makes."""
        token = _CALLER_LOOP.set(asyncio.get_running_loop())
        try:
            return await asyncio.to_thread(
                self.put,
                env,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
                context_id=context_id,
            )
        finally:
            _CALLER_LOOP.reset(token)

    def plugin_for(self, agent_id: str) -> ReceiveApi:
        return self._plugins.get(str(agent_id), self.plugin)

    def set_plugin(self, agent_id: str, plugin: ReceiveApi) -> None:
        self._plugins[str(agent_id)] = plugin

    def quiet(self) -> bool:
        """True when no inbox has a pending message and no turn is running."""
        with self._lock:
            if self._inflight:
                return False
        return self.counts.pending == 0

    def wait_quiet(self, timeout_s: float = 30.0) -> bool:
        """Drain ``inbox``/``hybrid`` workers. On-delegation leftover inform does not hold the run."""
        if not self._async_agents():
            if self.quiet():
                self._mark_quiet()
            return True
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while time.monotonic() < deadline:
            if self._async_idle():
                self._mark_quiet()
                return True
            time.sleep(0.05)
        idle = self._async_idle()
        if idle:
            self._mark_quiet()
            return True
        raise AgentCommError("inbox did not drain")

    def _mark_quiet(self) -> None:
        if self.events and self.events[-1].kind == "run.quiet":
            return
        self.events.append(InboxEvent(kind="run.quiet"))

    def _async_agents(self) -> set[str]:
        named_async = {aid for aid, plugin in self._plugins.items() if _wakes_on_enqueue(plugin)}
        named_sync = {aid for aid, plugin in self._plugins.items() if not _wakes_on_enqueue(plugin)}
        if not _wakes_on_enqueue(self.plugin):
            return named_async
        with self._lock:
            running = {aid for aid, _session in self._inflight}
        known = {aid for aid, _session in self._runs} | set(self._plugins) | running
        known |= {aid for aid, _session in self.mailbox.queue.keys()}
        return (known - named_sync) | named_async

    def _async_idle(self) -> bool:
        agents = self._async_agents()
        if not agents:
            return True
        with self._lock:
            if any(agent_id in agents for agent_id, _session in self._inflight):
                return False
        return not any(agent_id in agents for agent_id, _session in self.mailbox.queue.keys())

    def read(self, session: str, agent_id: str, n: int) -> str:
        """Take up to ``n`` waiting messages out for the model, rendered by the agent's plugin."""
        with self.mailbox.lock(session, agent_id):
            queued = self.mailbox.queue.pending(session, agent_id=agent_id)[:n]
            taken = self.mailbox.queue.remove(session, {item.input_id for item in queued}, agent_id=agent_id)
        batch = tuple(item.envelope for item in taken if item.envelope is not None)
        for env in batch:
            self.counts.delivered += 1
            self._event("take", env)
        return self.plugin_for(agent_id).render(batch) if batch else ""

    def peek(self, session: str, agent_id: str) -> str:
        """The waiting messages rendered the same way, left in the queue."""
        batch = tuple(env for env in self.view(agent_id, session).pending)
        return self.plugin_for(agent_id).render(batch) if batch else ""

    def snapshot(self, session: str, agent_id: str) -> list[dict[str, Any]]:
        """Pending envelopes of one inbox, as plain data for a checkpoint."""
        items = self.mailbox.queue.pending(session, agent_id=agent_id)
        return [_wire(item.envelope) for item in items if item.envelope is not None]

    def restore(self, session: str, agent_id: str, rows: Sequence[dict[str, Any]]) -> None:
        """Replace the pending envelopes of one inbox from a checkpoint."""
        self.mailbox.queue.clear_agent(session, agent_id)
        for row in rows:
            env = _from_wire(row)
            self.mailbox.queue.enqueue(
                session,
                env.body,
                source="channel" if env.channel else "peer",
                actor=env.sender,
                agent_id=agent_id,
                envelope=env,
            )

    def _submit(
        self,
        env: Envelope,
        plugin: ReceiveApi,
        key: tuple[str, str],
        correlation_id: int,
        caller_call_id: str,
        context_id: str,
    ) -> Any:
        self.counts.enqueued += 1
        run = self._run_for(env, correlation_id=correlation_id, caller_call_id=caller_call_id, context_id=context_id)
        with self.mailbox.lock(env.session, env.recipient):
            text = self._fold_waiting(env, plugin, env.body)
        return self.mailbox.submit(
            env.session,
            text,
            source="channel" if env.channel else "peer",
            run=self._guarded_run(key, run, env),
            actor=env.sender,
            agent_id=env.recipient,
            envelope=env,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
        )

    def _fold_waiting(self, env: Envelope, plugin: ReceiveApi, text: str) -> str:
        """Concat queued inform/publish onto this turn when the plugin merges that way."""
        merge = str(getattr(plugin, "merge", "concat") or "concat")
        items = self.mailbox.queue.pending(env.session, agent_id=env.recipient)
        waiting = [
            item.envelope
            for item in items
            if item.envelope is not None and item.envelope.intent not in {"", "task", "ask"}
        ]
        if merge != "concat" or not waiting:
            batch: tuple[Envelope, ...] = (env,)
        else:
            pending = tuple(waiting) + (env,)
            now = time.time()
            oldest = min((now - item.sent_at for item in pending), default=0.0)
            view = InboxView(depth=len(pending), oldest_age_s=max(oldest, 0.0), pending=pending)
            batch = tuple(plugin.take(view)) or (env,)
            if env.id not in {item.id for item in batch}:
                batch = (*batch, env)
            taken_ids = {item.id for item in batch if item.id != env.id}
            for gone in self.mailbox.queue.remove(env.session, taken_ids, agent_id=env.recipient):
                if gone.envelope is not None:
                    self.counts.delivered += 1
                    self._event("take", gone.envelope)
        rendered = plugin.render(batch)
        if len(rendered) > MAX_MESSAGE_SIZE:
            raise AgentCommError("render exceeds max size")
        return rendered or text or env.body

    def _enqueue_only(
        self,
        env: Envelope,
        at: str | int,
        *,
        correlation_id: int,
        caller_call_id: str,
        context_id: str,
    ) -> None:
        self.counts.enqueued += 1
        self.mailbox.queue.enqueue(
            env.session,
            env.body,
            source="channel" if env.channel else "peer",
            at=at,
            actor=env.sender,
            agent_id=env.recipient,
            envelope=env,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
        )

    def _forward_to(
        self, address: str, env: Envelope, correlation_id: int, caller_call_id: str, context_id: str
    ) -> Any:
        """Pass the message to the agent ``address``, as sent by its own sender; the caller gets that agent's answer."""
        try:
            hops = max(0, int(env.headers.get(HOPS, "0")))
        except (TypeError, ValueError):
            hops = 0
        if hops >= FORWARD_LIMIT:
            self._refuse(env)
            raise AgentCommError(f"forwarded {FORWARD_LIMIT} times: {env.recipient} -> {address}")
        self._event("forward", env)
        hop = replace(env, id=f"{env.id}>{address}", recipient=address, headers={**env.headers, HOPS: str(hops + 1)})
        put = self._forward or self.put
        return put(hop, correlation_id=correlation_id, caller_call_id=caller_call_id, context_id=context_id)

    def _apply_overflow(self, env: Envelope, plugin: ReceiveApi) -> str | None:
        limit = int(getattr(plugin, "limit", 64) or 64)
        overflow = str(getattr(plugin, "overflow", "reject") or "reject")
        depth = self.view(env.recipient, env.session).depth
        if depth < limit:
            return None
        if overflow == "drop_newest":
            self._drop(env)
            return "dropped"
        if overflow == "drop_oldest":
            dropped = self.mailbox.queue.pop(env.session, agent_id=env.recipient)
            if dropped is not None:
                self.counts.dropped += 1
                if dropped.envelope is not None:
                    self._event("drop", dropped.envelope)
            return None
        raise AgentCommError("inbox overflow")

    def _inject(self, env: Envelope) -> None:
        self.counts.enqueued += 1
        self.counts.delivered += 1
        self._event("inject", env)
        assert self._steer is not None
        self._steer(env.recipient, env.body, "after")

    def _wake(self, agent_id: str, session: str) -> None:
        event = self._wakers.get((str(agent_id), str(session)))
        loop = self._worker_loop
        if event is not None and loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(event.set)

    def start_worker(self, agent_id: str, session: str) -> None:
        """Wake on enqueue for ``inbox`` and ``hybrid``: one asyncio task per agent and session."""
        key = (str(agent_id), str(session))
        with self._lock:
            if key in self._workers:
                return
            loop = self._ensure_worker_loop()
            self._workers[key] = None  # claimed

        async def start() -> None:
            event = asyncio.Event()
            event.set()  # look once at what is already queued
            self._wakers[key] = event
            self._workers[key] = asyncio.get_running_loop().create_task(self._worker(key), name=f"inbox-{agent_id}")

        asyncio.run_coroutine_threadsafe(start(), loop).result()

    def _ensure_worker_loop(self) -> asyncio.AbstractEventLoop:
        """The loop that holds every worker task of this host. Caller holds ``self._lock``."""
        if self._worker_loop is None:
            loop = asyncio.new_event_loop()
            self._worker_loop = loop
            self._worker_thread = new_thread(self._run_worker_loop, args=(loop,), name="inbox-workers", daemon=True)
            self._worker_thread.start()
        return self._worker_loop

    @staticmethod
    def _run_worker_loop(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        loop.run_forever()

    def close(self) -> None:
        self._stop.set()
        loop, thread = self._worker_loop, self._worker_thread
        if loop is None or loop.is_closed():
            return

        async def stop() -> None:
            for event in self._wakers.values():
                event.set()
            tasks = [task for task in self._workers.values() if task is not None]
            if tasks:
                await asyncio.wait(tasks, timeout=2)

        try:
            asyncio.run_coroutine_threadsafe(stop(), loop).result(timeout=5)
        except Exception:  # a task that will not stop is abandoned with its daemon thread
            logger.exception("inbox workers did not stop")
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=2)

    async def _worker(self, key: tuple[str, str]) -> None:
        """Sleep until a message arrives, then run turns until the inbox is empty. No polling."""
        event = self._wakers[key]
        plugin = self.plugin_for(key[0])
        while True:
            await event.wait()
            if self._stop.is_set():
                return
            event.clear()
            while not self._stop.is_set() and await asyncio.to_thread(self._serve_one, key, plugin):
                pass

    def _serve_one(self, key: tuple[str, str], plugin: ReceiveApi) -> bool:
        """Run one batch for ``key`` if the plugin says so. False when there is nothing more to do now."""
        agent_id, session = key
        if key in self._inflight:
            return False
        view = self.view(agent_id, session)
        agent = AgentView(status="idle", turn_count=self._turns.get(key, 0))
        if not view.pending or not plugin.activate(view, agent):
            return False
        want: set[str] = set()
        for item in plugin.take(view):
            if item.intent not in _CALLER_INTENTS:  # a call is run by its caller, not by the worker
                want.add(item.id)
        if not want:
            return False
        run = self._runs.get(key)
        if run is None and self._send is not None:
            send = self._send

            def run(body: str) -> Any:
                return send(agent_id, body, 0, "", "")

        if run is None:
            return False
        # One turn at a time per agent and session (I1): the worker takes the same lock a calling turn holds.
        with self.mailbox.lock(session, agent_id):
            taken = [item.envelope for item in self.mailbox.queue.remove(session, want, agent_id=agent_id)]
            batch = [env for env in taken if env is not None]
            if not batch:
                return False
            text = plugin.render(tuple(batch))
            if len(text) > MAX_MESSAGE_SIZE:
                for env in batch:
                    self._refuse(env)
                return True
            self._event("take", batch[0])
            self._enter(key)
            lead = batch[0]
            token = _CALLER_LOOP.set(self._worker_loop)
            try:
                with (
                    bound_envelope(lead),
                    _bound_validated(merge_headers(dict(lead.headers))),
                    bound_wait_path(lead.wait_path + (agent_id,)),
                ):
                    self._wait(run(text))
                for env in batch:
                    self.counts.delivered += 1
                    self._event("deliver", env)
            except Exception:
                # a failed turn is one refused batch; the worker stays alive for the next message
                logger.exception("inbox turn of %s failed", agent_id)
                for env in batch:
                    self.counts.refused += 1
                    self._event("refuse", env)
                    self._tell_failed(env, sys.exc_info()[1])
            finally:
                _CALLER_LOOP.reset(token)
                self._leave(key)
        return True

    def _tell_failed(self, env: Envelope, exc: BaseException | None) -> None:
        """Tell the agent that sent a queued message the turn it started failed (an ``inform`` in its inbox).

        A call has its caller waiting, which gets the error; a queued message has nobody. A notice about a notice
        is never sent, and the user is not an agent with an inbox."""
        if (
            env.headers.get(FAILURE_NOTICE)
            or env.sender in {"", "user", env.recipient}
            or env.sender.startswith("user")
        ):
            return
        depth = len(env.wait_path) + 1
        notice = replace(
            env,
            id=f"{env.id}!failed",
            sender=env.recipient,
            recipient=env.sender,
            body=f"[failed] {env.recipient} could not handle your message {env.id}: {exc}",
            fields={"intent": "inform"},
            headers={FAILURE_NOTICE: str(depth)},  # the chain goes on: a sender that answers by resending is cut off
            wait_path=(),
        )
        try:
            (self._forward or self.put)(notice)
        except Exception:  # the sender may have no inbox left to tell
            logger.debug("failure notice to %s not delivered", env.sender, exc_info=True)

    def _enter(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._inflight[key] = self._inflight.get(key, 0) + 1

    def _leave(self, key: tuple[str, str]) -> None:
        with self._lock:
            count = self._inflight.get(key, 0) - 1
            if count > 0:
                self._inflight[key] = count
            else:
                self._inflight.pop(key, None)

    def _wait_on(self, waiter: str, target: str) -> bool:
        """Record that ``waiter`` waits for ``target``. False (nothing recorded) when that closes a cycle."""
        with self._lock:
            if self._reaches(target, waiter):
                return False
            self._waiting.setdefault(waiter, []).append(target)
            return True

    def _stop_waiting(self, waiter: str, target: str) -> None:
        with self._lock:
            targets = self._waiting.get(waiter, [])
            if target in targets:
                targets.remove(target)
            if not targets:
                self._waiting.pop(waiter, None)

    def _reaches(self, start: str, goal: str) -> bool:
        """True when ``goal`` is ``start`` or is waited on, directly or not, by ``start``. Caller holds the lock."""
        seen: set[str] = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node == goal:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(self._waiting.get(node, ()))
        return False

    def _run_for(
        self,
        env: Envelope,
        *,
        correlation_id: int,
        caller_call_id: str,
        context_id: str,
    ) -> Callable[[str], Any]:
        bound = self._runs.get((env.recipient, env.session))
        if bound is not None:
            return bound
        send = self._send
        if send is None:
            raise AgentCommError(f"no inbox for {env.recipient!r} in session {env.session!r}")

        def run(text: str) -> Any:
            return send(env.recipient, text, correlation_id, caller_call_id, context_id)

        return run

    def _wait(self, result: Any) -> Any:
        """Finish a turn that returned an awaitable: on the loop its caller came from, else on a loop of its own."""
        if not inspect.isawaitable(result):
            return result
        loop = _CALLER_LOOP.get() or self._loop
        if loop is not None and loop.is_running():
            return asyncio.run_coroutine_threadsafe(_as_coroutine(result), loop).result()
        try:
            return await_on_loop(result)
        except RuntimeError as exc:
            if "sync plugin can wait" not in str(exc):
                raise
        return asyncio.run(_as_coroutine(result))

    def _guarded_run(self, key: tuple[str, str], run: Callable[[str], Any], env: Envelope) -> Callable[[str], Any]:
        """The turn of one item: what the link received is bound for the turn (``inbound_send``) and its path."""

        def wrapped(text: str) -> Any:
            self._turns[key] = self._turns.get(key, 0) + 1
            with bound_envelope(env), bound_wait_path(env.wait_path + (env.recipient,)):
                return self._wait(run(text))

        return wrapped

    def _bounds(self, env: Envelope, plugin: ReceiveApi | None = None) -> None:
        if len(env.body) > MAX_MESSAGE_SIZE:
            raise AgentCommError("message exceeds max size")
        _field_bounds(env.fields)
        chosen = plugin or self.plugin
        limit = int(getattr(chosen, "limit", 64) or 64)
        overflow = str(getattr(chosen, "overflow", "reject") or "reject")
        depth = self.view(env.recipient, env.session).depth
        if depth >= limit and overflow == "reject":
            raise AgentCommError("inbox overflow")

    def _drop(self, env: Envelope) -> None:
        self.counts.enqueued += 1
        self.counts.dropped += 1
        self._event("drop", env)

    def _refuse(self, env: Envelope) -> None:
        self.counts.enqueued += 1
        self.counts.refused += 1
        self._event("refuse", env)

    def _event(self, kind: str, env: Envelope) -> None:
        depth = self.view(env.recipient, env.session).depth
        plugin = str(getattr(self.plugin_for(env.recipient), "plugin_id", "") or "")
        self.events.append(
            InboxEvent(
                kind=kind,
                id=env.id,
                session=env.session,
                sender=env.sender,
                recipient=env.recipient,
                channel=env.channel,
                depth=depth,
                plugin=plugin,
            )
        )
        _emit_transport(kind, env, depth=depth, plugin=plugin)


_TRANSPORT_KIND = {"put": MESSAGE_SENT, "take": MESSAGE_RECEIVED, "deliver": MESSAGE_COMPLETED}


def _emit_transport(kind: str, env: Envelope, *, depth: int, plugin: str) -> None:
    """A host decision as a transport event (``local`` protocol), when transport observability is on.

    ``put`` is the send, ``take`` the start of the turn, ``deliver`` its end; a drop, refusal, decline, queue or
    forward is an internal event with the decision in ``event``. Off is a no-op."""
    if not is_enabled():
        return
    try:
        emit_transport(
            TransportEvent(
                kind=_TRANSPORT_KIND.get(kind, INTERNAL),
                protocol="local",
                side="client" if kind == "put" else "server",
                correlation_key=env.id,
                source=SOURCE_HOOK,
                timestamp=time.time(),
                session_id=env.session,
                agent_id=env.sender if kind == "put" else env.recipient,
                attributes={
                    "source": env.sender,
                    "target": env.recipient,
                    "intent": env.intent,
                    "channel": env.channel,
                    "event": kind,
                    "depth": depth,
                    "plugin": plugin,
                },
            )
        )
    except Exception:  # observing never fails a message
        logger.debug("local transport emit failed", exc_info=True)


async def _as_coroutine(awaitable: Any) -> Any:
    return await awaitable


def _wire(env: Envelope) -> dict[str, Any]:
    return {
        "id": env.id,
        "session": env.session,
        "sender": env.sender,
        "recipient": env.recipient,
        "sent_at": env.sent_at,
        "body": env.body,
        "fields": {str(key): str(value) for key, value in env.fields.items()},
        "headers": {str(key): str(value) for key, value in env.headers.items()},
    }


def _from_wire(row: dict[str, Any]) -> Envelope:
    fields = row.get("fields") or {}
    headers = row.get("headers") or {}
    return Envelope(
        id=str(row.get("id") or ""),
        session=str(row.get("session") or ""),
        sender=str(row.get("sender") or ""),
        recipient=str(row.get("recipient") or ""),
        sent_at=float(row.get("sent_at") or 0),
        body=str(row.get("body") or ""),
        fields=dict(fields) if isinstance(fields, dict) else {},
        headers=dict(headers) if isinstance(headers, dict) else {},
    )


def quiet_across(stats: Sequence[dict[str, Any]]) -> bool:
    """True when every host is idle and nothing is on a transport: all sent messages have arrived somewhere."""
    return all(row["quiet"] for row in stats) and sum(row["sent"] for row in stats) == sum(
        row["received"] for row in stats
    )
