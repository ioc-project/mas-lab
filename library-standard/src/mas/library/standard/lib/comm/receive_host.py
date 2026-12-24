#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Host of the agent inbox: queue, envelope checks, and the receive API plugin.

The receive API plugin (when one is named) runs after these checks. The host
enforces I1 to I6 whatever the plugin does.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import logging
import secrets
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field, fields, replace
from typing import Any

from mas.library.standard.lib.comm.activation import IDLE, WAITING, Activation, Refused
from mas.library.standard.lib.comm.headers import _bound_validated, merge_headers
from mas.library.standard.lib.comm.host_rules import (
    close_turn,
    decide,
    first_run,
    flow,
    forwards,
    life_step,
    route_call,
    turn_outcome,
)
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.message import bound_envelope
from mas.library.standard.lib.comm.payload import MAX_MESSAGE_SIZE
from mas.library.standard.lib.comm.turn_end import (
    _TURN,
    BOUND_HEADER,
    FAILURE_CLASS_HEADER,
    TURN_ERROR_HEADER,
    BoundReached,
    TurnLog,
    answers_user,
    check_end,
    turn_message_id,
)
from mas.library.standard.lib.stack.trace import child_traceparent
from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
from mas.library.standard.plugins.send_api.builtin import is_user_address
from mas.runtime.aio import await_on_loop, new_thread
from mas.runtime.contracts.agent_comm import (
    AgentCommError,
    Declined,
    InboundSend,
    PeerBusy,
    bound_context,
    bound_depth,
    bound_inbound,
    bound_span,
    bound_trace,
    current_context,
    current_depth,
    inbound_send,
    span_of,
)
from mas.runtime.contracts.apis import Api, ApiNotDeclared, build_api, declared_uses
from mas.runtime.contracts.carried import (
    UNKNOWN_FIELD,
    UNSUPPORTED,
    CarriedRefusal,
    Offer,
    Packet,
    Profile,
    Receiver,
    Verifier,
)
from mas.runtime.contracts.receive_api import (
    AgentView,
    Decision,
    Envelope,
    InboxView,
    ReceiveApi,
    split_fields,
)
from mas.runtime.contracts.turn_end import TurnContext, TurnEnd, bound_turn_passed
from mas.runtime.driver.executors import ctx_calls
from mas.runtime.driver.tables import Driven
from mas.runtime.machines import spec as _machines
from mas.runtime.machines.carry import Carrier, declaration_of
from mas.runtime.reliability.classes import failure_class_of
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

RUNNING, PAUSED, ABORTED = "running", "paused", "aborted"
WHEN_BUSY = frozenset({"queue", "busy", "inject", "drop"})
FIELD_COUNT = 32
FIELD_KEY = 128
FIELD_VALUE = 4096
SEEN_LIMIT = 4096  # resend ids kept per inbox
HOPS = "x-forward-hops"
FORWARD_LIMIT = 8  # hops of one message across receive APIs
FAILURE_NOTICE = "x-mas-failure"  # headers of the inform that tells a sender its queued message failed
_CALLER_INTENTS = frozenset({"", "task", "ask"})
_WAITING_INTENTS = frozenset({"", "task", "ask", "inform"})  # the sends whose caller waits for the answer


def sender_waits(own_host: Any, agent_id: str, session: str, intent: str) -> Any:
    """Context for a send: the sender's own host records that it waits, when the send is one that waits."""
    mark = getattr(own_host, "waiting_on_call", None)
    if mark is None or intent not in _WAITING_INTENTS or not agent_id:
        return nullcontext()
    return mark(agent_id, session, current_context(), delegation=intent in _CALLER_INTENTS)


EVENT_LIMIT = 4096
REQUEST_LIMIT = 1024  # open requests, and finished turns, kept per inbox

# The timers of an inbox, the messages that wait and the slot are the machine ``host_flow`` (``host_rules.flow``): one
# timer is its ``timer``. The host holds what the spec does not: the due time and the token of each armed timer, the
# envelopes, and the messages a due timer puts.

logger = logging.getLogger(__name__)

# The event loop a call to ``aput`` came from: that call's turn is awaited there, not on another caller's loop.
_CALLER_LOOP: contextvars.ContextVar[asyncio.AbstractEventLoop | None] = contextvars.ContextVar(
    "mas_inbox_caller_loop", default=None
)


def _wakes_on_enqueue(plugin: ReceiveApi) -> bool:
    return "inbox.wake" in _inbox_uses(type(plugin))


@functools.cache
def _inbox_uses(cls: type) -> frozenset[str]:
    """What a receive API class declares, read once per class (``USES``, see ``mas.runtime.contracts.apis``)."""
    return declared_uses(cls, "receive_api")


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


class HostPaused(AgentCommError):
    """The session is paused and this message needs a turn now (its sender waits for the answer): it is refused."""

    def __init__(self, session: str) -> None:
        super().__init__(f"session {session!r} is paused: a call that needs a turn now is refused until it resumes")
        self.session = session


class HostAborted(AgentCommError):
    """The session was aborted: every message is refused, and the queue was refused with it."""

    def __init__(self, session: str) -> None:
        super().__init__(f"session {session!r} was aborted: it takes no more messages")
        self.session = session


@dataclass(frozen=True)
class EnvelopeCheck:
    """What the host decided about one envelope, before any plugin runs."""

    envelope: Envelope
    ignored_fields: tuple[str, ...] = ()


@dataclass
class _Request:
    """One request as an agent sees it: its turns so far and when it started."""

    started: float  # ``time.monotonic()``; a checkpoint keeps the time elapsed since
    rounds: int = 0


class Paused(str):
    """The text of a turn that stopped to wait for a human: it is not over, so no turn end call is made yet.

    The run that carries the human's answer on goes through :meth:`ReceiveHost.resume_paused`, which ends it."""


def trace_of(traceparent: str | None) -> str:
    """The trace id of a W3C ``traceparent``, or ``""``."""
    parts = str(traceparent or "").split("-")
    return parts[1] if len(parts) == 4 else ""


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
    reason: str = ""
    trace: str = ""  # a turn event: the request, the slot's context id, and the hop of the work at this agent
    context: str = ""
    hop: str = ""  # the transport's id for the work (the A2A task id), else the turn id (``id``)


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
        if first_run(prior is not None):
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
    turn_no: dict[str, int] = state_field(default_factory=dict)  # turns run per "agent<TAB>session"
    routed: dict[str, list[str]] = state_field(default_factory=dict)  # per turn id in progress: its end sends so far
    settled: dict[str, str] = state_field(default_factory=dict)  # per finished turn id: what it did with the token
    rounds: dict[str, int] = state_field(default_factory=dict)  # turns per "agent<TAB>session<TAB>trace"
    elapsed: dict[str, float] = state_field(default_factory=dict)  # seconds since each of those reached the agent
    timers: dict[str, float] = state_field(default_factory=dict)  # per "agent<TAB>session<TAB>id": wall-clock due time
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
        now = time.monotonic()
        with host._lock:
            self.turn_no = dict(host._turn_no)
            self.rounds = {"\t".join(k): r.rounds for k, r in host._requests.items()}
            self.elapsed = {"\t".join(k): now - r.started for k, r in host._requests.items()}
            for log in host._open.values():  # a turn in progress is replayed by a resume: its number and round again
                name = f"{log.agent}\t{log.session}"
                self.turn_no[name] = min(self.turn_no.get(name, log.number), log.number - 1)
                request = f"{name}\t{log.trace}"
                if request in self.rounds:
                    self.rounds[request] -= 1
            self.routed = {tid: ["\t".join(item) for item in log.sent] for tid, log in host._open.items()}
            self.settled = dict(host._settled)
            self.timers = {"\t".join(k): at for k, (at, _token) in host._timers.items()}

    def after_restore(self) -> None:
        host = self.host
        with host._lock:  # the turn a resume replays gets the id it had, and does not send its answer twice
            host._turn_no = dict(self.turn_no)
            host._routed = dict(self.routed)
            host._settled = OrderedDict(self.settled)
            now = time.monotonic()
            host._requests = OrderedDict(
                (tuple(name.split("\t")), _Request(now - self.elapsed.get(name, 0.0), rounds))
                for name, rounds in self.rounds.items()
            )
        if self.origin == self.own_origin:
            return  # a backtrack inside the process: messages are outside events, the live inbox stays as it is
        host = self.host
        for row in self.queues.values():
            host.restore(row.session, row.agent, row.items)
        for name, at in self.timers.items():
            agent, session, timer = name.split("\t")
            host.set_timer(agent, session, timer, at - host.clock())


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
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.mailbox = mailbox
        self.clock = clock  # wall clock of the timers: a due time means the same after a checkpoint load
        self.open_sessions: set[str] = set(open_sessions or ())
        self.server = server
        self.plugin: ReceiveApi = plugin or OnDelegation()
        self.fallback_session = ""
        self._plugins: dict[str, ReceiveApi] = {}
        self._carriers: dict[str, list[Carrier]] = {}  # recipient agent -> the tables that take carried state
        self._receivers: dict[str, Receiver] = {}  # recipient agent -> negotiation, signature and replay checks
        self._send = send
        self._forward = forward
        self._runs: dict[tuple[str, str], Callable[[str], Any]] = {}
        self._seen: OrderedDict[tuple[str, str, str, str], Future[Any]] = OrderedDict()
        self._slots: dict[tuple[str, str, str], Activation] = {}  # (agent, session, context) -> who is active there
        self._turns: dict[tuple[str, str], int] = {}
        self._steer: Callable[[str, str, str], Any] | None = None
        self._turn_ends: dict[str, tuple[TurnEnd, Callable[..., Any] | None]] = {}
        self._requests: OrderedDict[tuple[str, str, str], _Request] = OrderedDict()
        self._turn_no: dict[str, int] = {}
        self._open: dict[str, TurnLog] = {}  # turn id -> the end sends of a turn in progress
        self._routed: dict[str, list[str]] = {}  # turn id -> sends a checkpoint saw, for a turn a resume replays
        self._settled: OrderedDict[str, str] = OrderedDict()
        # the turn of an agent and session waiting for a human, and the message that started it (none for a user turn)
        self._paused: dict[tuple[str, str], tuple[TurnLog, InboundSend | None]] = {}
        self.ingress: dict[str, str] = {}  # request trace -> the user address of the endpoint the request came in by
        self._wakers: dict[tuple[str, str], asyncio.Event] = {}
        self._workers: dict[tuple[str, str], Any] = {}
        self._worker_loop: asyncio.AbstractEventLoop | None = None
        self._worker_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.events: deque[InboxEvent] = deque(maxlen=EVENT_LIMIT)
        self.counts = InboxCounts()
        # agent -> its last failed inbox turn, until a later turn of it succeeds
        self._failed_turns: dict[str, BaseException] = {}
        # (agent, session, id) -> (wall-clock due time, its asyncio token): the timers armed by the ``timer`` plugin
        self._timers: dict[tuple[str, str, str], tuple[float, object]] = {}
        # Timers past their token check, whose message is about to be put: a cancel can no longer stop them.
        self._firing: dict[tuple[str, str, str], object] = {}
        self._lock = threading.Lock()
        # lifecycle of a run: the sessions paused and aborted ("" is every session); see ``pause``
        self._held: set[str] = set()
        self._aborted: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.state = InboxState(host=self)
        self._doors: dict[int, tuple[ReceiveApi, Api]] = {}  # id of a plugin -> (it, the API it was handed)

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

    def set_turn_end(self, agent_id: str, plugin: TurnEnd, *, call: Callable[..., Any] | None = None) -> None:
        """How ``agent_id``'s turns end: ``plugin`` names the call, and ``call(name, args, headers)`` makes it through
        the send tool, as the model's call goes (a result may be awaitable); the receive loop waits for it."""
        self._turn_ends[str(agent_id)] = (plugin, call)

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
                "quiet": not self._slots and not self._timers and self.counts.pending == 0,
                "sent": self.counts.sent,
                "received": self.counts.received,
            }

    def bind_carrier(
        self,
        agent_id: str,
        carrier: Carrier,
        *,
        verifier: Verifier | None = None,
        algorithms: tuple[str, ...] = (),
        signing_required: bool = False,
        trusted: bool = True,
    ) -> Receiver:
        """A table of ``agent_id`` that takes the state a message carries (``carries:``, ``on_receive``). The agent's
        :class:`Receiver` (negotiation, signature, replay) is rebuilt from all its tables; a hop inside one process is
        a trusted channel, a wire hop is declared ``trusted=False`` and needs a ``verifier``."""
        agent = str(agent_id)
        tables = self._carriers.setdefault(agent, [])
        tables.append(carrier)
        receiver = Receiver(
            agent,
            declaration_of([c.machine for c in tables], algorithms=algorithms, signing_required=signing_required),
            verifier,
            trusted,
        )
        self._receivers[agent] = receiver
        return receiver

    def carried_receiver(self, agent_id: str) -> Receiver | None:
        return self._receivers.get(str(agent_id))

    def accept_offer(self, agent_id: str, sender: str, offer: Offer) -> Profile:
        """Negotiation, receiving half: answer ``sender``'s offer for ``agent_id``, or refuse."""
        receiver = self._receivers.get(str(agent_id))
        if receiver is None:
            raise CarriedRefusal(UNSUPPORTED, f"{agent_id} takes no carried state")
        return receiver.accept_offer(sender, offer)

    def _admit_carried(self, env: Envelope) -> None:
        """The door for carried state, before any turn: the proof and the signature first, then each field, then the
        tables. A message with carried state is taken only when it was negotiated, authentic where it must be, fresh,
        for this recipient, and every field is owned by a table of the recipient within its type. Nothing is ignored and
        nothing changes when it is refused."""
        if env.carried:
            self.admit_carried(env.sender, env.recipient, env.carried)

    def admit_carried(self, sender: str, recipient: str, bag: Mapping[str, Any]) -> None:
        """The door for a protocol that checks a request before it becomes a message (an HTTP gate): the same checks
        and the same steps of the tables as a message that enters the inbox, with no message."""
        receiver = self._receivers.get(recipient)
        if receiver is None:
            raise CarriedRefusal(UNKNOWN_FIELD, f"no table of {recipient} takes carried state")
        admitted = receiver.admit(sender, Packet.from_bag(bag))
        for carrier in self._carriers[recipient]:
            mine = {n: v for n, v in admitted.fields.items() if n.startswith(f"{carrier.machine.name}.")}
            if mine:
                carrier.admit(mine)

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
        if check_end(env.sender, env.recipient, env.headers):
            self._event("duplicate", env)  # the termination a resumed turn makes again
            return None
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
        if life_step(self._life(env.session), "put")[1] == "refuse":
            self._refuse(env)
            raise HostAborted(env.session)
        if checked.ignored_fields:
            self._event("ignored_fields", env)
        plugin = self.plugin_for(env.recipient)
        try:
            self._bounds(env, plugin)
            self._admit_carried(env)
        except AgentCommError:
            self._refuse(env)
            raise
        sender, recipient, session, mid, sent_at = env.sender, env.recipient, env.session, env.id, env.sent_at
        view = self.view(env.recipient, env.session)
        key = (env.recipient, env.session)
        slot = (*key, context_id)  # one turn at a time in each context of an agent
        with self._lock:
            state = self._state(slot)
            busy = state != IDLE
            agent = AgentView(
                status="running" if busy else "idle", turn_count=self._turns.get(key, 0), waiting=state == WAITING
            )
            decision = plugin.decide(env, view, agent)
            # the table adjusts the plugin's action: a steer needs a turn to steer, a paused session starts nothing
            # (a call, whose sender waits for the answer, is declined; any other message keeps its place in the queue)
            action = decide(
                decision.action,
                life=self._life(env.session),
                busy=busy,
                steerable=self._steer is not None,
                caller=env.intent in _CALLER_INTENTS,
            )
            if action == "decline_paused":
                decision = Decision("decline", reason="paused")
            elif action != decision.action:
                decision = Decision(action)
            starts = decision.action == "start"
            if starts:
                self._on(slot, "start")
        env = replace(env, sender=sender, recipient=recipient, session=session, id=mid, sent_at=sent_at)
        if decision.action in {"drop", "decline"}:
            try:  # a plugin refuses a message only through the door it declared (``inbox.refuse``)
                return self._door(plugin).inbox.refuse(env, decision)
            except ApiNotDeclared:  # not declared: the refusal was refused (and traced); the host serves the message
                decision = self._serve_fallback(env, slot)
                starts = decision.action == "start"
                if not starts:
                    return self._queue(env, decision.at, correlation_id, caller_call_id, context_id)
        if decision.action == "forward":
            return self._forward_to(decision.address, env, correlation_id, caller_call_id, context_id)
        try:
            dropped = self._apply_overflow(env, plugin)
        except Exception:
            if starts:
                self._leave(key, context_id)
            raise
        if dropped is not None:
            if starts:
                self._leave(key, context_id)
            return dropped
        if decision.action == "steer":
            self._inject(env)
            return "injected"
        if decision.action == "queue":
            try:  # a plugin queues a message only through the door it declared (``inbox.enqueue``)
                return self._door(plugin).inbox.enqueue(env, decision.at, correlation_id, caller_call_id, context_id)
            except ApiNotDeclared:
                decision = self._serve_fallback(env, slot)
                starts = decision.action == "start"
                if not starts:  # busy or paused: the host queues it itself, as a plugin's default would
                    return self._queue(env, decision.at, correlation_id, caller_call_id, context_id)
        turn_context = decision.context if decision.action == "start" and decision.context else context_id
        try:
            result = self._submit(env, plugin, key, correlation_id, caller_call_id, turn_context, context_id)
        except Exception:
            self.counts.refused += 1
            self._event("refuse", env)
            raise
        finally:
            self._leave(key, context_id)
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

    def _life(self, session: str) -> str:
        """The lifecycle of ``session`` here: ``aborted`` (for good), ``paused``, or ``running``."""
        if "" in self._aborted or session in self._aborted:
            return ABORTED
        if "" in self._held or session in self._held:
            return PAUSED
        return RUNNING

    def pause(self, session: str = "") -> None:
        """Pause ``session`` (every session by default): no turn starts from the queue, a message that waits for
        nobody is queued as usual and a call that needs a turn now is refused (:class:`HostPaused`). A turn that is
        running is the kernel's to pause. Pausing twice, or an aborted session, changes nothing."""
        with self._lock:
            if life_step(self._life(session), "pause")[1] == "paused":
                self._held.add(str(session))

    def resume(self, session: str = "") -> bool:
        """Resume what :meth:`pause` held: the queue is served again, in order, each message once. False when the
        session was aborted (an abort is final) or was not paused."""
        with self._lock:
            if life_step(self._life(session), "resume")[1] != "resumed":
                return False
            self._held.discard(str(session))
            keys = {(k[0].split("\x1f")[0], k[1]) for k in self.mailbox.queue.keys() if self._life(k[1]) == RUNNING}
        for key in sorted(keys):
            self._wake(*key)
            if not _wakes_on_enqueue(self.plugin_for(key[0])):
                self._serve_waiting(key)
        return True

    def abort(self, session: str = "") -> int:
        """Abort ``session`` (every session by default), for good: what waited in the queue is refused (each sender
        of an asynchronous message is told, as for a failed turn), timers are dropped, a turn parked for a human is
        dropped, and every later message is refused (:class:`HostAborted`). A turn that is running ends by itself
        (the kernel aborts it) and gives its slot back as any turn does. Returns the messages refused."""
        refused: list[Envelope] = []
        with self._lock:
            self._aborted.add(str(session))
            self._held.discard(str(session))
            for key in [k for k in self.mailbox.queue.keys() if self._life(k[1]) == ABORTED]:
                ids = {item.input_id for item in self.mailbox.queue.pending(key[1], agent_id=key[0])}
                refused += [i.envelope for i in self.mailbox.queue.remove(key[1], ids, agent_id=key[0]) if i.envelope]
            for key in [k for k in self._timers if self._life(k[1]) == ABORTED]:
                del self._timers[key]
            for key in [k for k in self._paused if self._life(k[1]) == ABORTED]:
                log, _record = self._paused.pop(key)
                self._open.pop(log.tid, None)
        exc = HostAborted(str(session))
        for env in refused:
            self.counts.refused += 1
            self._event("refuse", env)
            self._tell_failed(env, exc)
        for key in list(self._wakers):
            self._wake(*key)
        return len(refused)

    def quiet(self) -> bool:
        """True when no inbox has a pending message or timer and no turn is running."""
        with self._lock:
            if self._slots or self._timers:
                return False
        return self.counts.pending == 0

    def wait_quiet(self, timeout_s: float | None = None) -> bool:
        """Drain ``inbox``/``hybrid`` workers for up to ``timeout_s`` (the caller's run budget).

        Without a time, wait until every worker is idle (the run's own timeout bounds a run that never goes idle).
        With a time, raise ``AgentCommError`` when the workers are not idle by then.
        On-delegation leftover inform does not hold the run.
        """
        if not self._async_agents():
            if self.quiet():
                self._mark_quiet()
            self.raise_unrecovered()
            return True
        deadline = float("inf") if timeout_s is None else time.monotonic() + max(0.0, float(timeout_s))
        while time.monotonic() < deadline:
            if self._async_idle():
                self._mark_quiet()
                self.raise_unrecovered()
                return True
            time.sleep(0.05)
        raise AgentCommError("inbox did not drain")

    def raise_unrecovered(self) -> None:
        """A failed inbox turn nobody recovered from (no later turn of that agent worked) fails the run."""
        if self._failed_turns:
            agent, exc = next(iter(self._failed_turns.items()))
            raise AgentCommError(f"inbox turn of {agent} failed and was not recovered: {exc}")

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
            running = {slot[0] for slot in self._slots}
        known = {aid for aid, _session in self._runs} | set(self._plugins) | running
        known |= {aid for aid, _session in self.mailbox.queue.keys()}
        return (known - named_sync) | named_async

    def async_idle(self) -> bool:
        """True when no asynchronous inbox of this host holds a message or runs a turn."""
        return self._async_idle()

    def set_timer(self, agent_id: str, session: str, timer: str, seconds: float) -> bool:
        """Arm timer ``timer`` of ``agent_id``: in ``seconds`` it puts a message from the agent to itself, whose text is
        the id. A timer of the same id is replaced. False when the agent's receive API starts no turn on a message.

        A pending timer keeps the inbox busy, so the run waits for it as for a message.
        """
        key = (str(agent_id), str(session), str(timer))
        with self._lock:
            if self._stop.is_set():
                return False
            if not _wakes_on_enqueue(self.plugin_for(key[0])):
                return False
            delay = max(0.0, float(seconds))
            token = object()
            flow("arm", timer=key in self._timers)  # armed, or replaced: either way the new due time and token win
            self._timers[key] = (self.clock() + delay, token)
            loop = self._ensure_worker_loop()

        def due() -> None:
            loop.create_task(asyncio.to_thread(self._fire_timer, key, token))

        loop.call_soon_threadsafe(loop.call_later, delay, due)
        return True

    def cancel_timer(self, agent_id: str, session: str, timer: str) -> bool:
        """Drop timer ``timer``. True only when nothing will be delivered for it; False when it was not armed or
        it is already firing (its message is being put, so the cancel came too late)."""
        key = (str(agent_id), str(session), str(timer))
        with self._lock:
            armed = self._timers.get(key)
            if armed is not None and self._firing.get(key) is armed[1]:
                return False  # the message is being put: the cancel came too late
            still, out = flow("cancel", timer=armed is not None)
            if not still and armed is not None:
                del self._timers[key]
            return out == "cancelled"

    def timers_of(self, agent_id: str, session: str) -> dict[str, float]:
        """The armed timers of ``agent_id`` in ``session``: id -> wall-clock due time."""
        with self._lock:
            return {k[2]: at for k, (at, _t) in self._timers.items() if k[:2] == (str(agent_id), str(session))}

    def _fire_timer(self, key: tuple[str, str, str], token: object) -> None:
        with self._lock:
            current = self._timers.get(key)
            if self._stop.is_set():
                return  # the host is closing
            live = current is not None and current[1] is token
            queued, active = self._flow_facts(key[0], key[1])
            _armed, out = flow("fire" if live else "stale", timer=live, queued=queued, active=active)
            if out not in ("begin", "queued"):
                return  # replaced or cancelled: a notice nobody waits for
            self._firing[key] = token  # from here a cancel returns False: the message is delivered
        agent_id, session, timer = key
        env = Envelope(
            id=f"timer-{uuid.uuid4().hex}",
            session=session,
            sender=agent_id,
            recipient=agent_id,
            sent_at=self.clock(),
            body=timer,
            fields={"intent": "inform"},
        )
        try:
            self.put(env)  # queued before the timer is dropped: a drain never sees neither
        except Exception:
            logger.exception("timer %s of %s not delivered", timer, agent_id)
        finally:
            with self._lock:
                if self._timers.get(key, (0.0, None))[1] is token:
                    del self._timers[key]
                if self._firing.get(key) is token:
                    del self._firing[key]

    def _async_idle(self) -> bool:
        with self._lock:
            if self._timers:
                return False
        agents = self._async_agents()
        if not agents:
            return True
        # queue first, then the turns: a message leaves the queue and enters a turn in one step (``_serve``)
        if any(agent_id in agents for agent_id, _session in self.mailbox.queue.keys()):
            return False
        with self._lock:
            return not any(slot[0] in agents for slot in self._slots)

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
        slot_context: str = "",
    ) -> Any:
        self.counts.enqueued += 1
        run = self._run_for(env, correlation_id=correlation_id, caller_call_id=caller_call_id, context_id=context_id)
        with self.mailbox.lock(env.session, env.recipient):
            text = self._fold_waiting(env, plugin, env.body)
        return self.mailbox.submit(
            env.session,
            text,
            source="channel" if env.channel else "peer",
            run=self._guarded_run(key, run, env, context_id),
            actor=env.sender,
            agent_id=env.recipient,
            envelope=env,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
            slot_context=slot_context,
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

    def _door(self, plugin: ReceiveApi) -> Api:
        """The inbox API handed to a receive plugin: built once from what its class declared, then looked up."""
        held = self._doors.get(id(plugin))
        if held is not None and held[0] is plugin:
            return held[1]
        api = build_api(
            "receive_api",
            str(plugin.plugin_id),
            _inbox_uses(type(plugin)),
            self.inbox_doors(),
        )
        self._doors[id(plugin)] = (plugin, api)
        return api

    def inbox_doors(self) -> dict[str, Callable[..., Any]]:
        """The host's own function behind each inbox API (what the kit checks the gate against)."""
        return {"inbox.enqueue": self._queue, "inbox.refuse": self._refusal}

    def _refusal(self, env: Envelope, decision: Decision) -> str:
        """The door ``inbox.refuse``: drop the message, or decline it to its sender (who is told why)."""
        if decision.action == "drop":
            self._drop(env)
            return "dropped"
        self._refuse(env)
        if decision.reason == "busy":
            raise PeerBusy(env.recipient)
        if decision.reason == "paused":
            raise HostPaused(env.session)
        raise Declined(decision.reason or "declined")

    def _queue(self, env: Envelope, at: str | int, correlation_id: int, caller_call_id: str, context_id: str) -> str:
        """The door ``inbox.enqueue``: put the message in the queue and wake the worker."""
        self._enqueue_only(env, at, correlation_id=correlation_id, caller_call_id=caller_call_id, context_id=context_id)
        self._wake(env.recipient, env.session)
        return env.id

    def _serve_fallback(self, env: Envelope, slot: tuple[str, str, str]) -> Decision:
        """What the host does with a message whose plugin used an inbox API it did not declare: it starts a turn when
        the agent is idle and the session runs, and queues it behind the turn otherwise. It is never dropped."""
        with self._lock:
            action = decide("fallback", life=self._life(env.session), busy=self._state(slot) != IDLE)
            if action == "start":
                self._on(slot, "start")
            return Decision(action)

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
            clamp=True,  # the plugin chose the place from a view the worker may have drained since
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
        if not forwards(hops, FORWARD_LIMIT):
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
        policy = overflow if overflow in {"drop_newest", "drop_oldest"} else "reject"
        verdict = decide(f"overflow_{policy}", full=depth >= limit)
        if verdict == "room":
            return None
        if verdict == "drop_newest":
            self._drop(env)
            return "dropped"
        if verdict == "drop_oldest":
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
        try:
            loop.run_forever()
        finally:  # a worker still waiting when the loop stops is cancelled, and the loop is closed
            tasks = asyncio.all_tasks(loop)
            for task in tasks:
                task.cancel()
            loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
            loop.close()

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            self._timers.clear()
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
            await asyncio.to_thread(self._serve, key, plugin, "serve")

    def _serve(self, key: tuple[str, str], plugin: ReceiveApi, entry: str) -> list[str]:
        """Serve what waits for ``key`` as ``host_serve`` says: ``serve`` (its worker was woken) or ``settled`` (a turn
        of the agent ended). The table goes on, batch after batch, until nothing is left to serve; the words it said, in
        order, are returned (the last one: ``idle``, ``drain`` or ``woke``)."""
        _, outs, _ = _SERVE.run(
            _SERVE.machine.initial(), entry, _Serving(self, key, plugin, worker=entry == "serve"), steps=None
        )
        return outs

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
        notice = replace(
            env,
            id=f"{env.id}!failed",
            sender=env.recipient,
            recipient=env.sender,
            body=f"[failed] {env.recipient} could not handle your message {env.id}: {exc}",
            fields={"intent": "inform"},
            headers={FAILURE_NOTICE: "1"},  # a notice about a notice is never sent
        )
        try:
            (self._forward or self.put)(notice)
        except Exception:  # the sender may have no inbox left to tell
            logger.debug("failure notice to %s not delivered", env.sender, exc_info=True)

    def _begin_request(self, key: tuple[str, str], trace: str) -> tuple[str, int, float]:
        """Count a turn of the request ``trace`` at this agent: the trace id, the turns it already ran here, and the
        seconds since it reached this agent. An unseen trace id opens a request; with none the request is new."""
        trace, now = trace or trace_of(child_traceparent(None)), time.monotonic()
        with self._lock:
            req = self._requests.get((*key, trace))
            if req is None:
                req = self._requests[(*key, trace)] = _Request(now)
                while len(self._requests) > REQUEST_LIMIT:
                    self._requests.popitem(last=False)
            req.rounds += 1
            return trace, req.rounds - 1, now - req.started

    def _run_turn(
        self,
        key: tuple[str, str],
        run: Callable[[str], Any],
        text: str,
        *,
        delegated: bool,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Run one turn; a turn of an agent with a ``turn_end`` is counted and ended by :meth:`_run_counted`.
        ``headers`` are those of the message that started it (its trace, an error mark)."""
        if key[0] not in self._turn_ends:
            return self._wait(run(text))
        marks = headers or {}
        trace = trace_of(marks.get("traceparent"))
        after_error = TURN_ERROR_HEADER in marks
        return self._run_counted(key, run, text, delegated=delegated, trace=trace, after_error=after_error)

    def _run_counted(
        self,
        key: tuple[str, str],
        run: Callable[[str], Any],
        text: str,
        *,
        delegated: bool,
        trace: str,
        after_error: bool = False,
    ) -> Any:
        """A turn of an agent with a ``turn_end``: counted per request, its termination logged, and, when it has
        none, its default action run once, after the whole turn (every model call and tool call).

        A delegation's answer goes back to its caller: that is its termination, and the turn may not end by a send.
        A request at its bound starts no turn: that is a failure of the agent, and goes the error path."""
        plugin, _ = self._turn_ends[key[0]]
        trace, done, elapsed = self._begin_request(key, trace)
        stop = None if delegated else plugin.stop(done, elapsed)
        with self._lock:
            number = self._turn_no[f"{key[0]}\t{key[1]}"] = self._turn_no.get(f"{key[0]}\t{key[1]}", 0) + 1
            tid = turn_message_id(trace, key[0], number)
            seen = [tuple(item.split("\t")) for item in self._routed.pop(tid, [])]
            log = TurnLog(key[0], list(seen), key[1], number, tid, delegated, list(seen), trace, after_error)
            self._open[tid] = log
        failure: Exception | None = None
        if stop is not None:
            self._event_turn(key, log, stop.reason)
            failure = BoundReached(f"the request reached its bound ({stop.reason}); the last message was: {text}")
        return self._finish(key, log, lambda: "" if failure is not None else run(text), failure)

    def _finish(self, key: tuple[str, str], log: TurnLog, run: Callable[[], Any], failure: Exception | None) -> Any:
        """Run (the rest of) the turn of ``log`` and end it, unless it stops again to wait for a human."""
        token = _TURN.set(log)  # the call the loop makes for the turn is in the turn: same id, same one-end rule
        scope = ExitStack()  # the turn passed its token: the model loop asks, and makes no more calls
        scope.enter_context(bound_turn_passed(lambda agent: log.agent == agent and log.state == IDLE))
        paused = False
        try:
            result = ""
            try:
                result = self._wait(run())
            except Exception as exc:
                failure = failure or exc
            if failure is None and isinstance(result, Paused):  # the run with the human's answer ends it
                paused = True
                with self._lock:
                    self._paused[key] = (log, inbound_send())
                return result
            standing, outcome = turn_outcome(
                failure=failure is not None,
                sent=bool(log.sent),
                delegated=log.delegated,
                user=any(is_user_address(to) for to, _, _ in log.sent),
            )
            if failure is not None and not standing:  # the termination stands: what failed after it is only recorded
                logger.info("turn_end.after_end turn=%s error=%s", log.tid, failure)
                self._event_turn(key, log, str(failure), "turn_end.after_end")
                failure = None
            self._end_turn(key, str(result), log.tid, log, outcome, failure)
            return result if failure is None else f"{key[0]} failed: {failure}"
        finally:
            _TURN.reset(token)
            scope.close()
            if not paused:
                with self._lock:
                    self._open.pop(log.tid, None)

    def resume_paused(
        self, agent_id: str, session: str, run: Callable[[], Any], loop: asyncio.AbstractEventLoop | None = None
    ) -> Any:
        """Carry on the turn of ``agent_id`` that waits for a human: ``run()`` feeds the answer and returns the rest of
        the turn (a :class:`Paused` text again, or its result; it raises when the turn failed). The turn then ends as
        any turn does, once. Without such a turn, ``run()`` is all there is. ``loop`` as for :meth:`run_request`."""
        key = (str(agent_id), str(session))
        with self._lock:
            log, record = self._paused.pop(key, (None, None))
        token = _CALLER_LOOP.set(loop)
        try:
            if log is None:
                return self._wait(run())
            headers = merge_headers({"traceparent": f"00-{log.trace}-{secrets.token_hex(8)}-01"})
            # the rest of the turn runs for the message that started it, as its start did
            started = (
                nullcontext()
                if record is None
                else bound_inbound(**{f.name: getattr(record, f.name) for f in fields(record)})
            )
            with self.mailbox.lock(key[1], key[0]), _bound_validated(headers), started:
                return self._finish(key, log, run, None)
        finally:
            _CALLER_LOOP.reset(token)

    def _event_turn(self, key: tuple[str, str], log: TurnLog, reason: str, kind: str = "turn_end") -> None:
        self.events.append(
            InboxEvent(
                kind,
                id=log.tid,
                session=key[1],
                sender=key[0],
                reason=reason,
                trace=log.trace,
                context=current_context(),
            )
        )

    def _end_turn(
        self,
        key: tuple[str, str],
        text: str,
        tid: str,
        log: TurnLog,
        outcome: str,
        failure: Exception | None,
    ) -> None:
        """Make the ``turn_end`` call of a finished turn that had no termination of its own, once.

        A failure no call sends on is raised again. The call ends the turn, so its message carries the turn's id and a
        repeat of the same turn is dropped by the receiver."""
        plugin, call = self._turn_ends[key[0]]
        with self._lock:
            settled = bool(self._settled.get(tid))
        step = close_turn(
            settled=settled,
            outcome=outcome,
            delegated=log.delegated,
            after_error=log.after_error,
            failure=failure is not None,
        )
        if step == "skip":  # a resumed turn that already ended
            logger.info("turn_end.skipped reason=already_ended turn=%s", tid)
            self._event_turn(key, log, "", "turn_end.skipped")
            if failure is not None:
                raise failure
            return
        # a turn that ended itself, or answers its caller, makes no call
        made = None
        if step == "make":
            record = inbound_send()
            error = str(failure) if failure is not None else ""
            made = plugin.end(TurnContext(outcome, record.sender if record is not None else "", error))
        self._event_turn(key, log, outcome)
        answered = made is not None and inbound_send() is None and answers_user(made)  # the user's turn answers itself
        route = route_call(
            made=made is not None, answered=answered, has_call=call is not None, failure=failure is not None
        )
        if answered:
            logger.info("turn_end.skipped reason=answered turn=%s", tid)
            self._event_turn(key, log, "answered", "turn_end.skipped")
        if route == "call":
            assert made is not None and call is not None
            headers = {TURN_ERROR_HEADER: key[0]} if failure is not None else None
            if headers is not None and isinstance(failure, BoundReached):
                headers[BOUND_HEADER] = key[0]
            if headers is not None and (failure_class := failure_class_of(failure)):
                headers[FAILURE_CLASS_HEADER] = failure_class
            body = f"{key[0]} failed: {failure}" if failure is not None else text
            self._check_sent(self._wait(call(made.name, {"message": body, **made.args}, headers)))
        elif route in {"raise", "answered_raise"}:
            raise failure  # nothing routes the failure: it goes up as it did before a turn end existed
        with self._lock:  # a failed send raised above: the turn is not settled, a retry sends with the same id
            self._settled[tid] = outcome
            while len(self._settled) > REQUEST_LIMIT:
                self._settled.popitem(last=False)

    @staticmethod
    def _check_sent(result: Any) -> None:
        """The send tool answers a refused call with ``[send] ...`` or ``[reply] ...`` text: the turn end fails."""
        if isinstance(result, str) and result.startswith(("[send]", "[reply]")):
            raise AgentCommError(result)

    def has_turn_end(self, agent_id: str) -> bool:
        """Does ``agent_id`` end its turns through a ``turn_end`` plugin?"""
        return str(agent_id) in self._turn_ends

    def run_request(
        self,
        agent_id: str,
        session: str,
        text: str,
        run: Callable[[str], Any] | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        ingress: str = "",
        trace: str = "",
    ) -> str:
        """A user input to ``agent_id``: a request with its own trace id, run and ended like any turn.

        ``ingress`` is the user address of the endpoint the input came in by (``user``, or ``user:<id>``): what the
        request's agents say to the user goes back there. ``trace`` (32 hex characters) is the request's trace id,
        the same for the same user turn so a replay of it sends nothing twice; a random one when it is left out.

        ``run`` is the turn itself when it is not the one bound for the agent (the session's own turn); ``loop`` is
        the loop an awaitable turn finishes on."""
        key = (str(agent_id), str(session))
        run = run or self._runs.get(key)
        if run is None:
            raise AgentCommError(f"no inbox for {agent_id!r} in session {session!r}")
        traceparent = f"00-{trace}-{secrets.token_hex(8)}-01" if trace else child_traceparent(None)
        if ingress:
            self.ingress[trace_of(traceparent)] = ingress
            while len(self.ingress) > REQUEST_LIMIT:
                self.ingress.pop(next(iter(self.ingress)))
        token = _CALLER_LOOP.set(loop)
        self._enter(key)  # the agent is busy: a message for it waits in its queue and runs after this turn
        try:
            headers = merge_headers({"traceparent": traceparent})
            # an agent with a turn_end runs one turn at a time with its inbox turns (I1), as before
            lock = self.mailbox.lock(key[1], key[0]) if key[0] in self._turn_ends else nullcontext()
            with lock, _bound_validated(headers), bound_trace(trace_of(traceparent)), bound_span(span_of(traceparent)):
                _emit_ingress(traceparent, agent_id, session)
                return self._run_turn(key, run, text, delegated=False, headers=headers)
        finally:
            self._leave(key)
            try:
                self._serve_waiting(key)
            finally:
                _CALLER_LOOP.reset(token)

    def _flow_facts(self, agent_id: str, session: str) -> tuple[int, bool]:
        """What the host has of one agent and session for ``host_flow``: the messages that wait, and whether a turn
        runs in some context (the slots kept are the busy ones)."""
        queued = len(self.mailbox.queue.pending(session, agent_id=agent_id))
        return queued, any(slot[:2] == (agent_id, session) for slot in self._slots)

    def _ends(self, key: tuple[str, str]) -> bool:
        """A turn of ``key`` is over: does ``host_flow`` say a batch waits (``batch``) or nothing does (``drain``)?"""
        with self._lock:
            timers = any(k[:2] == key for k in self._timers)
            queued = self._flow_facts(*key)[0]
        return flow("end", timer=timers, queued=queued, active=True)[1] == "batch"

    def _serve_waiting(self, key: tuple[str, str]) -> None:
        """A turn of ``key`` ended: what waited in its queue is served (``host_serve``): its worker is woken, or this
        thread serves, one turn per batch, when the agent's receive API has no worker (``on-delegation``)."""
        self._serve(key, self.plugin_for(key[0]), "settled")

    def _state(self, slot: tuple[str, str, str]) -> str:
        found = self._slots.get(slot)
        return found.state if found is not None else IDLE

    def _on(self, slot: tuple[str, str, str], event: str, limit: int | None = None) -> str:
        """Apply ``event`` to the slot (the caller holds the lock) and return its output; an idle slot is not kept."""
        found = self._slots.setdefault(slot, Activation())
        try:
            return found.on(event, limit)
        finally:
            if found.state == IDLE:
                self._slots.pop(slot, None)

    def _enter(self, key: tuple[str, str], context: str = "") -> None:
        with self._lock:
            self._on((*key, context), "start")

    def _leave(self, key: tuple[str, str], context: str = "") -> None:
        with self._lock:
            self._on((*key, context), "finish")

    @contextmanager
    def waiting_on_call(
        self, agent_id: str, session: str, context: str = "", *, delegation: bool = False
    ) -> Iterator[None]:
        """Mark ``agent_id`` as waiting, in ``context``, for the answer of a call it sent. The sender sets it before
        it sends.

        Only this host's own agent is recorded: no other host is read. The receive API plugin sees it as
        ``AgentView.waiting`` and decides (by default it declines a call, so two agents that call each other at
        once cannot both wait for ever). A ``delegation`` is refused past the ``max_delegations`` of the agent's
        ``turn_end`` (answers a turn leaves open) and past its ``max_depth`` (delegations that lead to this turn).
        """
        slot = (str(agent_id), str(session), str(context or ""))
        plugin = self._turn_ends.get(slot[0], (None, None))[0] if delegation else None
        limit = getattr(plugin, "max_delegations", None)
        depth = getattr(plugin, "max_depth", None)
        if depth is not None and current_depth() >= depth:
            raise AgentCommError(
                f"this request already went through {current_depth()} delegations (the limit is {depth})"
            )
        with self._lock:
            try:
                self._on(slot, "delegate", limit)
            except Refused as exc:
                raise AgentCommError(str(exc)) from exc
        try:
            yield
        finally:
            with self._lock:
                self._on(slot, "answer")
            self._wake(slot[0], slot[1])  # what was queued while it waited is served now, not at the next message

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
            return await_on_loop(_as_coroutine(result))  # a wrapper: closed unstarted when there is no home loop
        except RuntimeError as exc:
            if "sync plugin can wait" not in str(exc):
                raise
        return asyncio.run(_as_coroutine(result))

    def _guarded_run(
        self, key: tuple[str, str], run: Callable[[str], Any], env: Envelope, context: str = ""
    ) -> Callable[[str], Any]:
        """The turn of one item: what the link received is bound for the turn (``inbound_send``) and its path."""

        depth = current_depth() + (1 if env.intent in _CALLER_INTENTS else 0)  # one more delegation leads here

        def wrapped(text: str) -> Any:
            self._turns[key] = self._turns.get(key, 0) + 1
            with (
                bound_envelope(env),
                bound_context(context),
                bound_depth(depth),
                bound_trace(trace_of(env.headers.get("traceparent"))),
                bound_span(span_of(env.headers.get("traceparent"))),
            ):
                return self._run_turn(key, run, text, delegated=env.intent in _CALLER_INTENTS, headers=env.headers)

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


class _Serving:
    """What the host does for one run of ``host_serve`` (E-HOST): each method is a command of the table and says in a
    word what happened. It holds the batch between the commands; the table says which comes next."""

    def __init__(self, host: ReceiveHost, key: tuple[str, str], plugin: ReceiveApi, *, worker: bool) -> None:
        self.host, self.key, self.plugin, self.worker = host, key, plugin, worker
        self.batch: list[Envelope] = []
        self.run_turn: Callable[[str], Any] | None = None
        self.text = ""
        self.failure: BaseException | None = None

    def ends(self) -> str:
        return "batch" if self.host._ends(self.key) else "drain"

    def wakes(self) -> str:
        return "wake" if decide("waiting", wakes=_wakes_on_enqueue(self.plugin)) == "wake" else "here"

    def wake(self) -> None:
        self.host._wake(*self.key)

    def take(self) -> str:
        """Out of the queue and into a turn in one step, when the gates say so: the plugin's view of the queue, its
        ``activate`` (a worker that waited for the turn of its agent does not ask), what it ``take``s, and a turn to run
        it with. ``nothing`` otherwise."""
        host, key, plugin = self.host, self.key, self.plugin
        agent_id, session = key
        if self.worker and host._stop.is_set():
            return "nothing"
        if decide("take", life=host._life(session), busy=host._state((*key, "")) != IDLE) != "go":
            return "nothing"
        view = host.view(agent_id, session)
        agent = AgentView(status="idle", turn_count=host._turns.get(key, 0))
        if not view.pending or not (not self.worker or plugin.activate(view, agent)):
            return "nothing"
        # a call is run by its caller, not by the worker
        want = {item.id for item in plugin.take(view) if item.intent not in _CALLER_INTENTS}
        if not want:
            return "nothing"
        run = host._runs.get(key)
        if run is None and host._send is not None:
            send = host._send

            def run(body: str) -> Any:
                return send(agent_id, body, 0, "", "")

        if run is None:
            return "nothing"
        self.run_turn = run
        # One turn at a time per agent and session (I1): the worker takes the same lock a calling turn holds.
        with host.mailbox.lock(session, agent_id):
            with host._lock:  # out of the queue and into a turn in one step: a drain never sees it in neither
                if decide("recheck", life=host._life(session)) != "go":  # a pause or abort landed since the check above
                    return "nothing"
                taken = [item.envelope for item in host.mailbox.queue.remove(session, want, agent_id=agent_id)]
                self.batch = [env for env in taken if env is not None]
                if self.batch:
                    host._on((*key, ""), "start")
        return "taken" if self.batch else "nothing"

    def render(self) -> str:
        try:
            self.text = self.plugin.render(tuple(self.batch))
            if len(self.text) > MAX_MESSAGE_SIZE:
                raise AgentCommError("render exceeds max size")
            self.host._event("take", self.batch[0])
        except Exception as exc:  # the batch left the queue and holds the slot: it is refused and released
            logger.exception("inbox batch of %s not rendered", self.key[0])
            self.failure = exc
            return "render_failed"
        return "rendered"

    def run(self) -> str:
        host, lead = self.host, self.batch[0]
        assert self.run_turn is not None
        token = _CALLER_LOOP.set(host._worker_loop or _CALLER_LOOP.get())
        try:
            with bound_envelope(lead), _bound_validated(merge_headers(dict(lead.headers))):
                host._run_turn(self.key, self.run_turn, self.text, delegated=False, headers=lead.headers)
        except Exception as exc:  # a failed turn is one refused batch; the worker stays alive for the next message
            logger.exception("inbox turn of %s failed", self.key[0])
            host._failed_turns[self.key[0]] = exc
            self.failure = exc
            return "run_failed"
        finally:
            _CALLER_LOOP.reset(token)
        return "ran"

    def deliver(self) -> None:
        for env in self.batch:
            self.host.counts.delivered += 1
            self.host._event("deliver", env)
        self.host._failed_turns.pop(self.key[0], None)  # a later turn that works: the sender or the agent recovered

    def refuse(self) -> None:
        for env in self.batch:
            self.host.counts.refused += 1
            self.host._event("refuse", env)
            self.host._tell_failed(env, self.failure)

    def release(self) -> str:
        self.host._leave(self.key)
        return "released"


_SERVE = Driven(_machines.load("host_serve"), ctx_calls.HOST_TABLE)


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
                    # the span the message carries: the ids that tie this event to the one that caused it
                    **({"traceparent": env.headers["traceparent"]} if env.headers.get("traceparent") else {}),
                },
            )
        )
    except Exception:  # observing never fails a message
        logger.debug("local transport emit failed", exc_info=True)


def _emit_ingress(traceparent: str, agent_id: str, session: str) -> None:
    """The root of a request: the span a user turn starts with, so every event of the request names a cause that
    is itself an event. Off (transport observability) is a no-op."""
    if not is_enabled():
        return
    try:
        emit_transport(
            TransportEvent(
                kind=INTERNAL,
                protocol="local",
                side="server",
                correlation_key=f"ingress:{span_of(traceparent)}",
                source=SOURCE_HOOK,
                timestamp=time.time(),
                session_id=session,
                agent_id=agent_id,
                attributes={
                    "target": agent_id,
                    "event": "ingress",
                    "trace_id": trace_of(traceparent),
                    "span_id": span_of(traceparent),
                },
            )
        )
    except Exception:  # observing never fails a message
        logger.debug("ingress emit failed", exc_info=True)


async def _as_coroutine(awaitable: Any) -> Any:
    return await awaitable


def _wire(env: Envelope) -> dict[str, Any]:
    row = {
        "id": env.id,
        "session": env.session,
        "sender": env.sender,
        "recipient": env.recipient,
        "sent_at": env.sent_at,
        "body": env.body,
        "fields": {str(key): str(value) for key, value in env.fields.items()},
        "headers": {str(key): str(value) for key, value in env.headers.items()},
    }
    if env.carried:  # opt-in: an inbox that holds no carried state is written exactly as before
        row["carried"] = dict(env.carried)
    return row


def _from_wire(row: dict[str, Any]) -> Envelope:
    fields = row.get("fields") or {}
    headers = row.get("headers") or {}
    carried = row.get("carried") or {}
    return Envelope(
        id=str(row.get("id") or ""),
        session=str(row.get("session") or ""),
        sender=str(row.get("sender") or ""),
        recipient=str(row.get("recipient") or ""),
        sent_at=float(row.get("sent_at") or 0),
        body=str(row.get("body") or ""),
        fields=dict(fields) if isinstance(fields, dict) else {},
        headers=dict(headers) if isinstance(headers, dict) else {},
        carried=dict(carried) if isinstance(carried, dict) else {},
    )


def quiet_across(stats: Sequence[dict[str, Any]]) -> bool:
    """True when every host is idle and nothing is on a transport: all sent messages have arrived somewhere."""
    return all(row["quiet"] for row in stats) and sum(row["sent"] for row in stats) == sum(
        row["received"] for row in stats
    )
