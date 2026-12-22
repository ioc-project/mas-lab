from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class SendContext:
    """Per-send envelope. The caller may set headers, intent, and steer mode; only the link sets sender and session.

    ``metadata`` is protocol-level data a link may carry next to the message (A2A message metadata): namespaced
    keys, set by a layer on the way down, never by a caller. ``session_hook`` is an opaque object a layer hands to
    the link so it can take part in the peer's session setup (the library's ``SessionHook``); the runtime never
    reads it. ``message_id`` is the id of the message a layer above fixed, so a resent message keeps it.
    ``session`` is the sender's MAS session; only the link sets it. ``fields`` is the caller's open key/value
    map for the inbox envelope (reserved keys and ``x.<owner>.<name>``); the link drops every other name.
    ``carried`` is the state a table of the sender sends to a table of the receiver (``<machine>.<field>``); only the
    sending host sets it, from the state of a table, and a link that cannot hold it refuses the send.
    ``service`` names the service of the receiving node the message is for, like a port; empty is the default
    service (the agent). A link that cannot carry a service is refused it before the send.
    """

    headers: Mapping[str, str] = field(default_factory=dict)
    intent: str = ""
    sender: str = ""
    mode: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)
    session_hook: Any = None
    message_id: str = ""
    session: str = ""
    fields: Mapping[str, str] = field(default_factory=dict)
    service: str = ""
    carried: Mapping[str, str | int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "carried", MappingProxyType(dict(self.carried)))
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    def __deepcopy__(self, memo: dict[int, Any]) -> SendContext:
        copied = SendContext(
            headers=dict(self.headers),
            intent=self.intent,
            sender=self.sender,
            mode=self.mode,
            metadata=dict(self.metadata),
            session_hook=self.session_hook,
            message_id=self.message_id,
            session=self.session,
            fields=dict(self.fields),
            service=self.service,
            carried=dict(self.carried),
        )
        memo[id(self)] = copied
        return copied

    def __reduce__(
        self,
    ) -> tuple[type[SendContext], tuple[Any, ...]]:
        # a session hook belongs to one live send and does not travel
        return (
            type(self),
            (
                dict(self.headers),
                self.intent,
                self.sender,
                self.mode,
                dict(self.metadata),
                None,
                self.message_id,
                self.session,
                dict(self.fields),
                self.service,
                dict(self.carried),
            ),
        )


_current_transport: ContextVar[str] = ContextVar(
    "mas_agent_comm_transport",
    default="",
)


def set_current_transport(protocol: str) -> None:
    _current_transport.set(protocol)


def consume_current_transport() -> str:
    protocol = _current_transport.get()
    _current_transport.set("")
    return protocol


class AgentCommError(RuntimeError):
    """Raised when an agent communication plugin cannot complete a send."""


class Declined(AgentCommError):
    """The receiver's receive API plugin declined the message (``Decision("decline", reason=...)``)."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason


class PeerBusy(Declined):
    """The peer's receive API plugin chose ``when_busy: busy``; the message was not queued."""

    def __init__(self, agent_id: str) -> None:
        super().__init__("busy", f"peer {agent_id!r} is busy")
        self.agent_id = agent_id


class LayerRefusal(AgentCommError):
    """A layer refused a call before anything was sent. The text is a value-free code and is the whole story: a
    caller reports it as it is, with no traceback."""


@dataclass(frozen=True)
class InboundSend:
    """Structured inbound fields. The text label is a hint to the model only."""

    sender: str
    intent: str
    session: str = ""
    channel: str = ""
    id: str = ""
    reply_to: str = ""
    fields: Mapping[str, str] = field(default_factory=dict)
    carried: Mapping[str, str | int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))
        object.__setattr__(self, "carried", MappingProxyType(dict(self.carried)))


_inbound: ContextVar[InboundSend | None] = ContextVar("mas_inbound_send", default=None)
_current_session: ContextVar[str] = ContextVar("mas_envelope_session", default="")
_current_context: ContextVar[str] = ContextVar("mas_envelope_context", default="")
_current_hop: ContextVar[str] = ContextVar("mas_envelope_hop", default="")
_current_trace: ContextVar[str] = ContextVar("mas_request_trace", default="")
_current_depth: ContextVar[int] = ContextVar("mas_delegation_depth", default=0)
_current_span: ContextVar[str] = ContextVar("mas_request_span", default="")
_send_traceparent: ContextVar[str] = ContextVar("mas_send_traceparent", default="")
# where the ambient ``traceparent`` of a turn is read from: the comm headers of the library register themselves here
_ambient_traceparent: list[Any] = []


def register_ambient_traceparent(reader: Any) -> None:
    """The comm headers tell the runtime where the ``traceparent`` of the running turn is (one reader, kept once)."""
    if reader not in _ambient_traceparent:
        _ambient_traceparent.append(reader)


def trace_of(traceparent: str | None) -> str:
    """The trace id of a W3C ``traceparent``, or ``""``."""
    parts = str(traceparent or "").split("-")
    return parts[1] if len(parts) == 4 and len(parts[1]) == 32 else ""


def span_of(traceparent: str | None) -> str:
    """The span id of a W3C ``traceparent``, or ``""``."""
    parts = str(traceparent or "").split("-")
    return parts[2] if len(parts) == 4 and len(parts[2]) == 16 else ""


def ambient_traceparent() -> str:
    """The ``traceparent`` the running turn arrived with (empty outside a turn or when it arrived with none)."""
    for reader in _ambient_traceparent:
        found = str(reader() or "")
        if found:
            return found
    return ""


def current_span() -> str:
    """The span of the message that caused the turn running now: the cause every event of the turn names.

    The span the host bound for the turn, else that of the ambient ``traceparent``; empty when there is none."""
    return _current_span.get() or span_of(ambient_traceparent())


def current_send_traceparent() -> str:
    """The ``traceparent`` the send in progress leaves with (the one its stack stamped); empty outside a send."""
    return _send_traceparent.get()


def inbound_send() -> InboundSend | None:
    """Structured sender and intent for this hop."""
    return _inbound.get()


def current_session() -> str:
    """The MAS session the host bound around this turn. Empty outside a turn."""
    return _current_session.get()


def current_context() -> str:
    """The context id of the turn running now: the activation token. Empty is the agent's default context."""
    return _current_context.get()


def current_hop() -> str:
    """The id the transport gave to this turn's work at this agent (the A2A task id); empty when it gave none."""
    return _current_hop.get()


def current_trace() -> str:
    """The trace id of the request the turn running now belongs to; empty when it came with none."""
    return _current_trace.get() or trace_of(ambient_traceparent())


def current_depth() -> int:
    """How many delegations lead to the turn running now (0 for a turn a user or a plain message started)."""
    return _current_depth.get()


@contextmanager
def bound_hop(hop: str) -> Iterator[str]:
    value = str(hop or "")
    token: Token[str] = _current_hop.set(value)
    try:
        yield value
    finally:
        _current_hop.reset(token)


@contextmanager
def bound_trace(trace: str) -> Iterator[str]:
    value = str(trace or "")
    token: Token[str] = _current_trace.set(value)
    try:
        yield value
    finally:
        _current_trace.reset(token)


@contextmanager
def bound_span(span: str) -> Iterator[str]:
    value = str(span or "")
    token: Token[str] = _current_span.set(value)
    try:
        yield value
    finally:
        _current_span.reset(token)


@contextmanager
def bound_send_traceparent(traceparent: str) -> Iterator[str]:
    """Mark the send in progress with the ``traceparent`` it leaves with, so what the link records of it names it."""
    value = str(traceparent or "")
    token: Token[str] = _send_traceparent.set(value)
    try:
        yield value
    finally:
        _send_traceparent.reset(token)


@contextmanager
def bound_depth(depth: int) -> Iterator[int]:
    token: Token[int] = _current_depth.set(depth)
    try:
        yield depth
    finally:
        _current_depth.reset(token)


@contextmanager
def bound_context(context: str) -> Iterator[str]:
    value = str(context or "")
    token: Token[str] = _current_context.set(value)
    try:
        yield value
    finally:
        _current_context.reset(token)


@contextmanager
def bound_session(session: str) -> Iterator[str]:
    value = str(session or "")
    token: Token[str] = _current_session.set(value)
    try:
        yield value
    finally:
        _current_session.reset(token)


@contextmanager
def bound_inbound(
    *,
    sender: str,
    intent: str = "",
    session: str = "",
    channel: str = "",
    id: str = "",
    reply_to: str = "",
    fields: Mapping[str, str] | None = None,
    carried: Mapping[str, str | int] | None = None,
) -> Iterator[InboundSend]:
    record = InboundSend(
        sender=str(sender or ""),
        intent=str(intent or ""),
        session=str(session or ""),
        channel=str(channel or ""),
        id=str(id or ""),
        reply_to=str(reply_to or ""),
        fields=dict(fields or {}),
        carried=dict(carried or {}),
    )
    token: Token[InboundSend | None] = _inbound.set(record)
    try:
        yield record
    finally:
        _inbound.reset(token)


@runtime_checkable
class AgentCommContract(Protocol):
    """Outbound send to a peer after delegation has already been decided.

    Inbound user turns are not this contract. They are
    ``ControlContract.send_message`` (A2A ``message/send``). Intent
    ``steer`` does not run a peer turn; a link that honours it maps the
    target to a control session, re-scopes the control handle to the
    sender, and calls ``ControlContract.steer``. The send
    ``context_id`` is not that session.

    ``headers`` is an optional string-to-string map. A link carries it in
    the envelope and restores it around the receiver. Only
    ``traceparent``, ``tracestate``, and ``baggage`` ride a later send.
    ``mas.*`` keys stay on this hop.

    ``context`` is the per-send envelope. The caller may set headers and
    intent; only the link sets sender.
    """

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
    ) -> str: ...
