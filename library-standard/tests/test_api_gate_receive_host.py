#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A receive plugin that uses an inbox API it did not declare: the host refuses it and serves the message itself."""

from __future__ import annotations

from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.library.standard.plugins.receive_api.doubles import Lossy
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.library.standard.plugins.receive_api.tool import Tool
from mas.runtime.contracts.receive_api import Decision, Envelope


def _env(**over: object) -> Envelope:
    values: dict[str, object] = {
        "id": "1",
        "session": "s1",
        "sender": "a",
        "recipient": "b",
        "sent_at": 1.0,
        "body": "hi",
        "fields": {},
        "headers": {},
    }
    values.update(over)
    return Envelope(**values)  # type: ignore[arg-type]


class _NoDoor(Lossy):
    """Drops every message, and declared nothing: not even the right to refuse."""

    USES = frozenset({"inbox.enqueue"})


class _Declines(ReceiveBase):
    USES = frozenset({"inbox.enqueue"})

    def decide(self, env, view, agent):  # noqa: ANN001, ANN201
        return Decision("decline", reason="no")


class _QueuesWithoutEnqueue(Inbox):
    USES = frozenset({"inbox.refuse"})

    def decide(self, env, view, agent):  # noqa: ANN001, ANN201
        return Decision("queue")


def test_a_refusal_the_plugin_did_not_declare_is_not_honoured_and_the_message_is_served() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=_NoDoor())
    host.bind("b", "s1", lambda text: text)
    host.put(_env())
    assert host.counts.dropped == 0 and host.counts.refused == 0


def test_a_decline_the_plugin_could_not_make_is_served_and_never_refused_to_the_sender() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=_Declines())
    host.bind("b", "s1", lambda text: text)
    host.put(_env())
    assert host.counts.refused == 0 and host.counts.dropped == 0


def test_a_queue_the_plugin_did_not_declare_is_served_by_the_host() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=_QueuesWithoutEnqueue())
    host.bind("b", "s1", lambda text: text)
    host.put(_env())
    assert host.counts.dropped == 0


def test_serve_starts_a_turn_when_idle_and_queues_behind_a_running_one() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool())
    host.bind("b", "s1", lambda text: text)
    slot = ("b", "s1", "")
    assert host._serve_fallback(_env(), slot).action in {"start", "queue"}
    assert host._serve_fallback(_env(), slot).action == "queue"
