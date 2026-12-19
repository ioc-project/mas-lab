#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Inbox message and receive API seam: types only.

The host owns the queue and the invariants. A receive API plugin decides what to do with each incoming message,
as one action of a closed set (:class:`Decision`), and says when a queued message starts a turn. This module names
the message, the decision and the reserved field keys. It adds nothing to the kernel.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, Protocol, get_args

RESERVED_FIELDS = frozenset({"channel", "intent", "reply_to", "in_reply_to", "ttl_s"})
LINK_SET_NAMES = frozenset({"id", "session", "sender", "recipient", "sent_at", "body", "headers", "fields", "carried"})
INTENTS = frozenset({"task", "ask", "inform", "publish", "steer"})


def _namespaced(key: str) -> bool:
    parts = str(key).split(".")
    return len(parts) >= 3 and parts[0] == "x" and all(parts)


def split_fields(raw: Mapping[str, str] | None) -> tuple[dict[str, str], tuple[str, ...]]:
    """Keep reserved keys and ``x.<owner>.<name>``. Drop link-set names and anything else."""
    kept: dict[str, str] = {}
    ignored: list[str] = []
    for key, value in dict(raw or {}).items():
        name = str(key)
        if name in LINK_SET_NAMES:
            ignored.append(name)
            continue
        if name in RESERVED_FIELDS or _namespaced(name):
            kept[name] = str(value)
            continue
        ignored.append(name)
    return kept, tuple(ignored)


@dataclass(frozen=True)
class Envelope:
    """One message for an agent's inbox.

    ``id``, ``session``, ``sender``, ``recipient`` and ``sent_at`` are set by the link.
    ``fields`` is caller-set and untrusted, like ``body``. The host reads
    only the reserved keys; every other key must be namespaced ``x.<owner>.<name>``.
    ``carried`` is the state a table sends to a table of the receiver (``<machine>.<field>``: a symbol or a number the
    table declared in ``carries``). The sending host sets it from the state of a table; a caller cannot, and a link
    that cannot hold it refuses the send.
    """

    id: str
    session: str
    sender: str
    recipient: str
    sent_at: float
    body: str
    fields: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    carried: Mapping[str, str | int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "carried", MappingProxyType(dict(self.carried)))
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))

    @property
    def channel(self) -> str:
        return str(self.fields.get("channel") or "")

    @property
    def intent(self) -> str:
        return str(self.fields.get("intent") or "")

    @property
    def reply_to(self) -> str:
        return str(self.fields.get("reply_to") or "")


Admit = Literal["accept", "drop", "refuse"]


@dataclass(frozen=True)
class InboxView:
    """Read-only peek at one agent's inbox. The host fills this; a plugin must not mutate it."""

    depth: int
    oldest_age_s: float
    pending: tuple[Envelope, ...] = ()
    plugin_state: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "plugin_state", MappingProxyType(dict(self.plugin_state)))


@dataclass(frozen=True)
class AgentView:
    """Whether the agent is in a turn. ``status`` is ``idle`` or ``running``. ``waiting`` is true while a call the
    agent sent is unanswered: a call that reaches it then may be one its own call waits on."""

    status: str
    turn_count: int = 0
    waiting: bool = False


Action = Literal["drop", "decline", "queue", "start", "steer", "forward"]
ACTIONS: frozenset[str] = frozenset(get_args(Action))


@dataclass(frozen=True)
class Decision:
    """What a receive API plugin does with one incoming message. One action of a closed set:

    ``drop`` (not for me, silently), ``decline`` (refuse with ``reason``; the caller is told), ``queue`` (wait in the
    inbox at ``at``: ``tail``, ``head`` or an index), ``start`` (run a turn now, in a new context, or in the
    context ``context`` when the plugin found it by id), ``steer`` (inject into the running turn) and ``forward``
    (pass to the agent ``address``).
    """

    action: Action
    at: str | int = "tail"
    reason: str = ""
    address: str = ""
    context: str = ""

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"unknown receive action {self.action!r}")
        if self.action == "forward" and not self.address:
            raise ValueError("forward needs an address")


class ReceiveApi(Protocol):
    """What happens to a received message. The host owns the queue and the invariants; this plugin does not."""

    plugin_id: str

    def decide(self, env: Envelope, view: InboxView, agent: AgentView) -> Decision: ...

    def activate(self, view: InboxView, agent: AgentView) -> bool: ...

    def take(self, view: InboxView) -> Sequence[Envelope]: ...

    def render(self, batch: Sequence[Envelope]) -> str: ...


class InboxHost(Protocol):
    """The session host that owns the inbox. Links call ``put``; the host starts turns.

    Types only. The implementation lives in library-standard. Call-and-return
    ids ride as keywords, not as envelope fields.
    """

    def put(
        self,
        env: Envelope,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> str: ...
