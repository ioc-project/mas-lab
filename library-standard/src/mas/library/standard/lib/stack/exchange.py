#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The exchange: what a protocol layer says on an envelope about each message it takes part in.

A protocol does more than run the agent. It also answers from its own state (read, list or cancel a task) and
sends on its own (a push notification). The rule of a stack is that **every message that crosses a protocol layer,
in either direction, is an exchange that passes through the layers above it**, so a layer that judges what comes in
or what goes out sees all of it, not only the agent's turn.

An exchange is a request envelope handed to ``serve``'s chain and the reply that chain returns. A layer acts on the
request (before it calls the handler), on the reply (after), on both or on neither: the default ``Layer.serve``
passes both through. The protocol layer fills these ``meta`` keys, so a layer reads the same names whatever the
protocol:

* :data:`OPERATION`: what is asked (:data:`TASK`, :data:`GET`, :data:`LIST`, :data:`CANCEL`, :data:`MANAGE`,
  :data:`NOTIFY`).
* :data:`DIRECTION`: :data:`IN` for a request a caller sent to this agent; :data:`OUT` for a message this side
  originates (a push), which no caller asked for and which no caller is verified for.
* ``context_id``, ``task_id``, ``message_id``: the ids the protocol parsed from the request, never from a layer.
* ``owner`` / ``sender``: the verified caller, when a layer below or the transport verified one. It is the
  recipient of the reply of an :data:`IN` exchange.
* ``destination``: where an :data:`OUT` message goes.
* ``stream``: true for an exchange whose reply is a stream (it has no single payload to judge).

The reply is whatever the terminal handler returns. A protocol that has a typed answer for a layer to judge
(the bytes an HTTP response will carry) returns a :class:`Reply`; the agent's turn returns its text. For an
:data:`OUT` exchange there is no reply to judge: what leaves is the envelope's own ``payload``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

OPERATION = "operation"
DIRECTION = "direction"

#: Operations: the agent's turn, and what a protocol serves or does from its own state.
TASK = "task"
GET = "get"
LIST = "list"
CANCEL = "cancel"
MANAGE = "manage"  # the protocol's own configuration: push settings, the extended card
NOTIFY = "notify"
OPERATIONS = frozenset({TASK, GET, LIST, CANCEL, MANAGE, NOTIFY})

#: Directions.
IN = "in"
OUT = "out"


@dataclass(frozen=True)
class Reply:
    """A reply a layer can judge: ``payload`` (bytes or text) and ``meta`` the protocol needs to send it back.

    A layer that changes the payload returns a new ``Reply`` (``with_payload``); the protocol adapter builds its own
    answer from the one it gets back, so ``meta`` is the adapter's, not the layers'.
    """

    payload: bytes | str = b""
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "meta", MappingProxyType(dict(self.meta)))

    def with_payload(self, payload: bytes | str) -> Reply:
        return Reply(payload, self.meta)


def reply_bytes(reply: Any) -> bytes:
    """The bytes of a reply a layer judges: a :class:`Reply`'s payload, a text, bytes or nothing.

    Anything else (a framework's own response object) is not something a layer can read without knowing the
    protocol: ``TypeError``, so the layer refuses what it cannot judge instead of judging its ``repr``.
    """
    payload = reply.payload if isinstance(reply, Reply) else reply
    if payload is None:
        return b""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if isinstance(payload, str):
        return payload.encode("utf-8")
    raise TypeError(f"cannot judge a {type(payload).__name__}")
