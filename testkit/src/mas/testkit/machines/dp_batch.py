#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A parallel batch of tool calls with one held for a human: what runs, what waits, what a pause and an answer do.

The model asked for three tools in one reply: ``a`` before the held call, ``h`` the held one, ``c`` after it.
Governance lets ``a`` go at once, holds ``h`` for a human and queues ``c`` behind it (it is judged only when the
calls before it are over). The state is the stage of each call and the lifecycle. A call is ``inflight`` (sent, no
return yet), ``held`` (waiting for a human), ``queued`` (not judged yet), ``done`` (its result, or the error row a
pause answers it with, is in the ledger) or ``gone`` (the turn ended without it). A human's answer given while paused
is kept in the hold (``allowed``, ``skipped``, ``blocked``) and acted on at the resume; the stricter answer wins.
When every call is done the kernel asks the model (``turn`` is ``model``); a block ends the turn (``idle``).
"""

from __future__ import annotations

from mas.testkit.machines.model import Input, Machine, Rule, Var

_HOLD = ("kernel-invariants#14", "kernel-invariants#23")
_ANSWER = ("kernel-invariants#14", "kernel-invariants#5", "kernel-invariants#36")
_PAUSE = ("kernel-invariants#4", "kernel-invariants#14", "kernel-invariants#23", "kernel-invariants#27")
_GONE = {"a": "'gone'", "h": "'gone'", "c": "'gone'", "turn": "'idle'"}
_ASKS = {"turn": "'model'"}


def _result(call: str, others: tuple[str, str]) -> tuple[Rule, ...]:
    """The return of ``call`` while the kernel runs: the batch goes on when no call is left in flight."""
    x, y = others
    here = f"ctrl == 'running' and turn == 'open' and {call} == 'inflight'"
    idle = f"{x} != 'inflight' and {x} != 'held' and {y} != 'inflight' and {y} != 'held'"
    launches = f"c == 'queued' and {idle}"  # the last call in flight is back and a call waits: it runs now
    asks = f"{x} == 'done' and {y} == 'done'"  # every call is done: the model is asked
    return (
        Rule(
            f"{call}_result", guard=f"{here} and {launches}", set={call: "'done'", "c": "'inflight'"}, out="'call_tool'"
        ),
        Rule(f"{call}_result", guard=f"{here} and {asks}", set={call: "'done'", **_ASKS}, out="'call_llm'"),
        Rule(
            f"{call}_result", guard=f"{here} and not ({launches}) and not ({asks})", set={call: "'done'"}, out="'noop'"
        ),
        Rule(f"{call}_result", guard=f"not ({here})", out="'none'"),
    )


def _answer(name: str, kept: str, power: int) -> tuple[Rule, ...]:
    """A human's answer to ``h`` (``power``: how strict it is)."""
    running = "ctrl == 'running' and turn == 'open' and h == 'held'"
    keeps = f"ctrl == 'paused' and turn == 'open' and rank < {power}"
    now = {
        "allow": ({"h": "'inflight'"}, "'call_tool'"),
        "skip": None,
        "block": (_GONE, "'answer'"),
    }[name]
    rules: list[Rule] = []
    if now is not None:
        rules.append(Rule(name, guard=running, set=now[0], out=now[1]))
    else:
        # a skip: the call is answered and the queue behind it runs now, even while an earlier call is still out;
        # with nothing queued the model is asked once no call is left
        rules += [
            Rule(name, guard=f"{running} and c == 'queued'", set={"h": "'done'", "c": "'inflight'"}, out="'call_tool'"),
            Rule(name, guard=f"{running} and c != 'queued' and a == 'inflight'", set={"h": "'done'"}, out="'noop'"),
            Rule(
                name,
                guard=f"{running} and c != 'queued' and a != 'inflight'",
                set={"h": "'done'", **_ASKS},
                out="'call_llm'",
            ),
        ]
    rules.append(Rule(name, guard=keeps, set={"h": f"'{kept}'"}, out="'none'"))
    rules.append(Rule(name, guard=f"not ({running}) and not ({keeps})", out="'none'"))
    return tuple(rules)


MACHINE = Machine(
    name="dp_batch",
    doc=__doc__.strip().splitlines()[0],
    vars=(
        Var("a", ("inflight", "done", "gone"), "inflight"),
        Var("h", ("held", "allowed", "skipped", "blocked", "inflight", "done", "gone"), "held"),
        Var("c", ("queued", "inflight", "done", "gone"), "queued"),
        Var("ctrl", ("running", "paused", "stopped"), "running"),
        Var("turn", ("open", "model", "idle"), "open"),
    ),
    derived=(
        (
            "rank",
            "0 if h != 'held' and h != 'allowed' and h != 'skipped' and h != 'blocked' "
            "else 1 if h == 'held' else 2 if h == 'allowed' else 3 if h == 'skipped' else 4",
        ),
    ),
    observe=("a", "h", "c", "ctrl", "turn"),
    inputs=(
        Input("a_result", where="a == 'inflight'", doc="the call before the held one returns", spec=_HOLD),
        Input("h_result", where="h == 'inflight'", doc="the held call, once let go, returns", spec=_HOLD),
        Input("c_result", where="c == 'inflight'", doc="the call after the held one returns", spec=_HOLD),
        Input(
            "allow",
            where="h == 'held' or h == 'allowed' or h == 'skipped' or h == 'blocked'",
            doc="a human lets the held call go",
            spec=_ANSWER,
        ),
        Input(
            "skip",
            where="h == 'held' or h == 'allowed' or h == 'skipped' or h == 'blocked'",
            doc="a human skips the held call",
            spec=_ANSWER,
        ),
        Input(
            "block",
            where="h == 'held' or h == 'allowed' or h == 'skipped' or h == 'blocked'",
            doc="a human blocks the held call",
            spec=_ANSWER,
        ),
        Input("pause", doc="the lifecycle pauses the turn", spec=_PAUSE),
        Input("resume", doc="the lifecycle resumes it", spec=("kernel-invariants#5", "kernel-invariants#23")),
        Input("abort", doc="the lifecycle aborts it", spec=("kernel-invariants#4", "kernel-invariants#34")),
    ),
    rules=(
        *_result("a", ("h", "c")),
        *_result("h", ("a", "c")),
        *_result("c", ("a", "h")),
        *_answer("allow", "allowed", 2),
        *_answer("skip", "skipped", 3),
        *_answer("block", "blocked", 4),
        # a pause cancels the calls in flight (an error row answers them) and keeps the hold, with the calls behind it;
        # with no hold left the turn ends
        Rule(
            "pause",
            guard="ctrl == 'running' and turn != 'idle' and h == 'held'",
            set={"ctrl": "'paused'", "a": "'done'"},
            out="'noop'",
        ),
        Rule(
            "pause",
            guard="ctrl == 'running' and (turn == 'idle' or h != 'held')",
            set={"ctrl": "'paused'", **_GONE},
            out="'noop'",
        ),
        Rule("pause", guard="ctrl != 'running'", out="'none'"),
        Rule("resume", guard="ctrl == 'paused' and h == 'held'", set={"ctrl": "'running'"}, out="'noop'"),
        Rule(
            "resume",
            guard="ctrl == 'paused' and h == 'allowed'",
            set={"ctrl": "'running'", "h": "'inflight'"},
            out="'noop+call_tool'",
        ),
        Rule(
            "resume",
            guard="ctrl == 'paused' and h == 'skipped'",
            set={"ctrl": "'running'", "h": "'done'", "c": "'inflight'"},
            out="'noop+call_tool'",
        ),
        Rule(
            "resume",
            guard="ctrl == 'paused' and h == 'blocked'",
            set={"ctrl": "'running'", **_GONE},
            out="'noop+answer'",
        ),
        Rule("resume", guard="ctrl == 'paused' and h == 'gone'", set={"ctrl": "'running'"}, out="'noop'"),
        Rule("resume", guard="ctrl != 'paused'", out="'none'"),
        Rule("abort", guard="ctrl != 'stopped'", set={"ctrl": "'stopped'", **_GONE}, out="'noop'"),
        Rule("abort", guard="ctrl == 'stopped'", out="'none'"),
    ),
)
