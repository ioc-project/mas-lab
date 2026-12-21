#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The decisions of the inbox host, read off its tables.

``host_life`` (running, paused, aborted), ``host_admit`` (what to do with a message the receive plugin has decided on,
who may start a batch, the policy of a full inbox) and ``forward_hops`` (the limit on forwards) are specs of the
runtime (``mas/runtime/machines/specs``). ``host_flow`` (a timer, the messages that wait and the slot) is run the same
way: the host projects what it has onto its state (``flow``). The host holds the facts (its slots, its paused and
aborted sessions, its plugin) and applies what a table outputs; it keeps no ``if`` chain over them. Each call builds
the state from the facts, runs one step and returns the output symbol.
"""

from __future__ import annotations

from mas.runtime.machines import spec as _machines

_LIFE = _machines.load("host_life")
_ADMIT = _machines.load("host_admit")
_HOPS = _machines.load("forward_hops")
_SEND = _machines.load("turn_send")
_OUTCOME = _machines.load("turn_outcome")
_CLOSE = _machines.load("turn_close")
_RESEND = _machines.load("resend")
_FLOW = _machines.load("host_flow")


def life_step(life: str, event: str) -> tuple[str, str]:
    """One step of the life of a session (``pause``, ``resume``, ``abort``, ``put``): the life after, the output."""
    (after,), out = _machines.step(_LIFE, (life,), event)
    return after, out


def decide(
    event: str,
    *,
    life: str = "running",
    busy: bool = False,
    steerable: bool = False,
    caller: bool = False,
    full: bool = False,
    wakes: bool = False,
) -> str:
    """What the host does for ``event`` (a plugin's action, ``fallback``, ``take``, ``recheck`` or ``overflow_*``)."""
    state = (
        life,
        "yes" if busy else "no",
        "yes" if steerable else "no",
        "yes" if caller else "no",
        "yes" if full else "no",
        "yes" if wakes else "no",
    )
    return _machines.step(_ADMIT, state, event)[1]


def forwards(hops: int, limit: int) -> bool:
    """Whether a message forwarded ``hops`` times may be forwarded once more."""
    return _machines.step(_HOPS, (hops,), "hop", limit=limit)[1] == "forward"


def _yn(*flags: bool) -> tuple[str, ...]:
    return tuple("yes" if flag else "no" for flag in flags)


def send_verdict(*, ends: bool, delegated: bool, ended: bool, again: bool) -> str:
    """What a send in a turn may do: ``ok``, ``repeat`` (a termination a checkpoint saw), or a refusal."""
    return _machines.step(_SEND, _yn(ends, delegated, ended, again), "send")[1]


def turn_outcome(*, failure: bool, sent: bool, delegated: bool, user: bool) -> tuple[bool, str]:
    """A finished turn: is its failure still standing after a termination forgave it, and how it ended."""
    state, _ = _machines.step(_OUTCOME, _yn(failure, sent, delegated, user), "forgive")
    return state[0] == "yes", _machines.step(_OUTCOME, state, "outcome")[1]


def close_turn(*, settled: bool, outcome: str, delegated: bool, after_error: bool, failure: bool) -> str:
    """``skip`` a settled turn, ``nocall``, or ``make`` the default call of its turn end plugin."""
    state = (*_yn(settled), outcome, *_yn(delegated, after_error, failure), "no", "no", "no")
    return _machines.step(_CLOSE, state, "end")[1]


def route_call(*, made: bool, answered: bool, has_call: bool, failure: bool) -> str:
    """What is done with the default call: ``answered`` (dropped), ``call``, ``raise`` the failure, or ``done``."""
    state = ("no", "no_send", "no", "no", *_yn(failure, made, answered, has_call))
    return _machines.step(_CLOSE, state, "route")[1]


def first_run(seen: bool) -> bool:
    """True when a key not seen before arrives (it runs); a key seen waits for the first result."""
    return _machines.step(_RESEND, ("done" if seen else "none",), "arrive")[1] == "run"


def flow(event: str, *, timer: bool = False, queued: int = 0, active: bool = False) -> tuple[bool, str]:
    """One step of ``host_flow`` from what the host has of one agent and session: is a timer armed, how many messages
    wait in the mailbox, does a turn run in some context of the slot. Returns ``(the timer is armed afterwards,
    output)``: ``arm``/``cancel`` say ``armed``, ``replaced``, ``cancelled``, ``unknown``; ``fire`` and ``msg`` say
    ``begin`` (a turn starts), ``queued`` (it waits behind one) or ``ignored``; ``end``, when a turn is over, says
    ``batch`` (messages wait: serve them) or ``drain`` (nothing does)."""
    state, out = _machines.step(_FLOW, ("armed" if timer else "off", queued, "active" if active else "idle"), event)
    return state[0] == "armed", out
