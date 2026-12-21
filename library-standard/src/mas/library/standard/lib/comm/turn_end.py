#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The receive loop's side of how a turn ends: its termination, its id, and the check of a turn end call.

A turn has at most one termination: a ``reply``, a delegation's answer, or a ``send`` with the end marker. Its id is
made from trace, agent and turn number, so a replayed turn sends once. The contract of a ``turn_end`` plugin, which
names the call a turn with no termination makes, is ``mas.runtime.contracts.turn_end``.
"""

from __future__ import annotations

import contextvars
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from mas.library.standard.lib.comm.activation import ACTIVE, IDLE
from mas.library.standard.lib.comm.host_rules import send_verdict
from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.contracts.send_api import AddressView
from mas.runtime.contracts.turn_end import EndCall, TurnEndError

# How a turn ended, besides the contract's ``no_send`` and ``error``: a termination to the user or a delegation's
# answer, or a termination to an agent or no one.
REPLY = "reply"
# The receive API of an agent with a ``turn_end`` that names none: its turns run in the inbox, one per message.
RECEIVE_API = {"type": "inbox", "params": {"merge": "per_message"}}

END_HEADER = "x-mas-end"  # on a send that is the turn's termination
TURN_ERROR_HEADER = "x-mas-turn-error"  # on the message a default action sends for a turn that failed: the agent
# beside it when the request reached its bound: how a ring ends, so a user told of it is not told of a failure
BOUND_HEADER = "x-mas-turn-bound"
# on the same message: the failure class of the turn's error (``fatal``, ``transient``...), when it had one
FAILURE_CLASS_HEADER = "x-mas-turn-failure-class"


class BoundReached(AgentCommError):
    """The request reached its bound: its turn starts no run and goes the error path."""


Sent = tuple[str, str, str]  # (recipient, intent, message id) of a delivered termination


@dataclass
class TurnLog:
    """The termination of one turn, as the inbox saw it."""

    agent: str
    sent: list[Sent] = field(default_factory=list)
    session: str = ""
    number: int = 0  # the turn's number at its agent
    tid: str = ""  # the turn's id: the id of the one message that ends it
    delegated: bool = False  # the turn answers the agent that delegated it: that answer is its termination
    replay: list[Sent] = field(default_factory=list)  # terminations a checkpoint saw: a resumed turn makes them again
    trace: str = ""  # the request the turn belongs to
    after_error: bool = False  # the turn was started by an error call: its own failure is raised, never sent on

    @property
    def state(self) -> str:
        """``idle`` once the turn passed its token (its termination was sent): it runs no more; else ``active``."""
        return IDLE if self.sent else ACTIVE


_TURN: contextvars.ContextVar[TurnLog | None] = contextvars.ContextVar("mas_turn_log", default=None)


def check_end(sender: str, recipient: str, headers: Mapping[str, str] | None) -> bool:
    """Refuse a send the turn may not make: a termination in a delegated turn (its answer to the caller is one), or
    any send after the turn's termination. True when this send is the termination a checkpoint saw (a resumed turn
    makes it again): the sender drops the repeat."""
    log = _TURN.get()
    if log is None or log.agent != sender:
        return False
    ends = END_HEADER in (headers or {})
    again = next((item for item in log.replay if item[0] == recipient), None) if ends else None
    verdict = send_verdict(ends=ends, delegated=log.delegated, ended=log.state == IDLE, again=again is not None)
    if verdict == "refuse_delegated":
        raise AgentCommError("this turn answers the agent that delegated it: it cannot end by a send")
    if verdict == "refuse_ended":
        raise AgentCommError("this turn already ended: it passed its token and sends nothing more")
    if verdict == "repeat":
        log.replay.remove(again)
        return True
    return False


def note_end(sender: str, recipient: str, intent: str, message_id: str, headers: Mapping[str, str] | None) -> None:
    """Record a delivered termination in the turn that made it (no-op outside a turn with a turn end). A send
    without the end marker informs; it does not end the turn."""
    log = _TURN.get()
    entry = (recipient, intent, message_id)
    if log is not None and log.agent == sender and END_HEADER in (headers or {}) and entry not in log.sent:
        log.sent.append(entry)


def current_turn_id(sender: str) -> str:
    """The id of the turn ``sender`` is in, or ``""``: the send that ends a turn carries it, so a repeat is dropped."""
    log = _TURN.get()
    return log.tid if log is not None and log.agent == sender else ""


def turn_message_id(trace: str, agent: str, turn: int) -> str:
    """The id of a turn's termination: the same turn always yields the same id, so a repeat is dropped."""
    return f"turn-end:{trace}:{agent}:{turn}"


def answers_user(call: EndCall) -> bool:
    """True when ``call`` answers the user (``reply``, or a send to a user address): in a turn the user started, that
    answer is already the turn's result."""
    from mas.library.standard.plugins.send_api.builtin import DelegateTo, Reply, Send, is_user_address
    from mas.runtime.contracts.send_api import SENDER

    api = next((a for a in (DelegateTo(), Send(), Reply()) if a.owns(call.name)), None)
    made = api.resolve(call.name, {"message": "-", **call.args}) if api is not None else None
    return made is not None and not isinstance(made, str) and (made.target == SENDER or is_user_address(made.target))


def check_call(
    key: str, call: EndCall, agent: str, reach: Mapping[str, AddressView], spec: Mapping[str, Any] | None, bounded: bool
) -> None:
    """Refuse a call that cannot run for ``agent`` (view ``reach[agent]``): not a tool of the send APIs its ``spec``
    names (or ``reply``, callable even when not offered), not ending the turn, a ``to`` that is the agent itself or
    outside its view (when ``reach`` has it), a ``send`` with no ``to`` over several addresses, or one that leads back
    round to the agent, through agents that each reach one other, when the request is not ``bounded``. Raises
    :class:`TurnEndError`."""
    from mas.library.standard.plugins.send_api.builtin import Reply, is_user_address
    from mas.runtime.contracts.send_api import ONLY, SENDER, SendApiError, build_send_api

    try:
        apis = [*build_send_api(spec), Reply()]
    except SendApiError as exc:
        raise TurnEndError(str(exc)) from exc
    api = next((a for a in apis if a.owns(call.name)), None)
    if api is None:
        raise TurnEndError(f"turn_end {key} calls {call.name!r}, which is not a tool of the agent's send APIs")
    made = api.resolve(call.name, {"message": "-", **call.args})
    if isinstance(made, str):
        raise TurnEndError(f"turn_end {key}: {made}")
    if not made.ends:
        raise TurnEndError(f"turn_end {key}: the call must end the turn (reply, or send with end: true)")
    view = reach.get(agent) or AddressView()
    if made.target == SENDER or is_user_address(made.target):
        return
    if made.target == ONLY:
        shown = api.select(view).addresses
        if len(shown) > 1:
            raise TurnEndError(
                f"agent {agent!r}: turn_end {key} calls {call.name} with no to and the agent reaches "
                f"{list(shown)}: name to, or make the topology directed"
            )
        if not shown:
            return
        hop = shown[0]
    elif made.target == agent or (agent in reach and made.target not in view.addresses):
        raise TurnEndError(f"agent {agent!r}: turn_end {key} sends to {made.target!r}, which the agent does not reach")
    else:
        hop = made.target
    if bounded:
        return
    seen = [agent]
    while hop not in seen:
        seen.append(hop)
        peers = (reach.get(hop) or AddressView()).peers
        if len(peers) != 1:
            break
        hop = peers[0]
    if hop == agent:
        raise TurnEndError(
            f"agent {agent!r}: turn_end sends the answer round {' -> '.join([*seen, agent])} "
            "with no bound: add max_turns or max_s"
        )
