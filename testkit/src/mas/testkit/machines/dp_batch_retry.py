#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A parallel batch in which governance asks for a retry of one call: the retry is part of the batch.

The model asked for three tools in one reply (``a``, ``b``, ``c``); governance answers *retry* the first time it sees
``b``. The retry happens while the batch is being committed, inside one step, so no input of the table is a retry: what
the table says is its effect. The retry is counted (``retries``), the retried call goes out under its own id with the
others, and every call is sent exactly once (``sent`` is the number of engine calls of the batch: three, never two
because the retried call was dropped, never four because it ran again). The calls then return, a pause or an abort
answers those still in flight, and the model is asked once all are done. The retry count stays until the next
turn starts.
"""

from __future__ import annotations

from mas.testkit.machines.model import Input, Machine, Rule, Var

_RETRY = ("kernel-invariants#22",)
_LIFE = ("kernel-invariants#22", "kernel-invariants#27", "kernel-invariants#34")
_GONE = {"a": "'gone'", "b": "'gone'", "c": "'gone'", "turn": "'idle'", "sent": "0"}


def _result(call: str, others: tuple[str, str]) -> tuple[Rule, ...]:
    x, y = others
    here = f"ctrl == 'running' and turn == 'open' and {call} == 'inflight'"
    last = f"{x} == 'done' and {y} == 'done'"
    return (
        Rule(f"{call}_result", guard=f"{here} and {last}", set={call: "'done'", "turn": "'model'"}, out="'call_llm'"),
        Rule(f"{call}_result", guard=f"{here} and not ({last})", set={call: "'done'"}, out="'noop'"),
        Rule(f"{call}_result", guard=f"not ({here})", out="'none'"),
    )


MACHINE = Machine(
    name="dp_batch_retry",
    doc=__doc__.strip().splitlines()[0],
    vars=(
        Var("a", ("inflight", "done", "gone"), "inflight"),
        Var("b", ("inflight", "done", "gone"), "inflight"),
        Var("c", ("inflight", "done", "gone"), "inflight"),
        Var("args", ("own", "mixed"), "own"),  # every call in flight carries the arguments the model gave it
        Var("retries", (0, 1), 1),
        Var("sent", (0, 3), 3),
        Var("ctrl", ("running", "paused", "stopped"), "running"),
        Var("turn", ("open", "model", "idle"), "open"),
    ),
    observe=("a", "b", "c", "args", "retries", "sent", "ctrl", "turn"),
    inputs=(
        Input("a_result", where="a == 'inflight'", doc="the first call returns", spec=_RETRY),
        Input("b_result", where="b == 'inflight'", doc="the retried call returns", spec=_RETRY),
        Input("c_result", where="c == 'inflight'", doc="the third call returns", spec=_RETRY),
        Input("pause", doc="the lifecycle pauses the turn", spec=_LIFE),
        Input("resume", doc="the lifecycle resumes it", spec=_LIFE),
        Input("abort", doc="the lifecycle aborts it", spec=_LIFE),
    ),
    rules=(
        *_result("a", ("b", "c")),
        *_result("b", ("a", "c")),
        *_result("c", ("a", "b")),
        Rule("pause", guard="ctrl == 'running'", set={"ctrl": "'paused'", **_GONE}, out="'noop'"),
        Rule("pause", guard="ctrl != 'running'", out="'none'"),
        Rule("resume", guard="ctrl == 'paused'", set={"ctrl": "'running'"}, out="'noop'"),
        Rule("resume", guard="ctrl != 'paused'", out="'none'"),
        Rule("abort", guard="ctrl != 'stopped'", set={"ctrl": "'stopped'", **_GONE}, out="'noop'"),
        Rule("abort", guard="ctrl == 'stopped'", out="'none'"),
    ),
)
