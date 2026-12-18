#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The design pattern scheduler: the phase the kernel is in between two events, and what each kind of event does to it.

The state is the phase the kernel rests in (``IDLE``, ``CTX_BUILD``, ``AWAITING_INGRESS``), the kind of call it
waits on (none, a model call, a tool call, several) and the lifecycle
(running, paused, stopped): a paused or stopped kernel
takes no event but the lifecycle's. ``EGRESS_PENDING`` and ``EVALUATING`` are only crossed inside a step: a
rule lists them in ``via``. The edges of the scheduler and what a step may do to the phase (``dp_model.EDGES`` and
``STEP``) are read from this table, not written twice.

The kernel is fed every input of the table under a governance double the driver switches: it blocks the first model
call, or holds a tool call for a human, when the input says so. A held call is the variable ``hold``: the kernel waits
on a tool the human has not yet allowed. A return nobody waits for is ignored when the kernel waits on nothing, and is
a boundary error, which ends the turn, when it waits on a call. A steer in the middle of a turn builds the context
again (``CTX_BUILD``) and keeps the call it waited on, so the next context asks for a second call and the kernel
waits on both (``many``); only the first such steer is fed, and nothing is fed while it waits on many.

The table is the spec ``dp_scheduler.yaml`` of the runtime; this module reads it and derives, for the kit, the edges
and the variants of the table for the patterns that do not follow ReAct's loop.
"""

from __future__ import annotations

from dataclasses import replace

from mas.testkit.machines.model import Machine, Move, Rule, load

PHASES = ("IDLE", "CTX_BUILD", "EGRESS_PENDING", "AWAITING_INGRESS", "EVALUATING")
RESTING = ("IDLE", "CTX_BUILD", "AWAITING_INGRESS")  # the phases a pattern rests in between two steps
REFUSED = ("steer_held", "user_fails", "late")  # steps the kernel undoes or ignores: they leave the phase as it was
ANYWHERE = ("pause", "resume", "abort")  # inputs that end the turn, or leave the phase as it was, in any phase

_ASK = {"phase": "'CTX_BUILD'"}
_IDLE = {"phase": "'IDLE'", "wait": "'none'", "hold": "'none'"}
_EVAL_CALL = ("EVALUATING", "EGRESS_PENDING")
_RESUMED = "phase == 'AWAITING_INGRESS'"  # a return is read only while the kernel waits at the ingress


def _running(*rules: Rule) -> tuple[Rule, ...]:
    """The rules of the inputs of a running kernel; a paused or a stopped one takes none of them, and says nothing."""
    out = [
        replace(r, guard=f"ctrl == 'running' and ({r.guard})" if r.guard != "True" else "ctrl == 'running'")
        for r in rules
    ]
    out += [
        Rule(name, guard="ctrl != 'running'", out="'none'", spec=("kernel-invariants#8",))
        for name in dict.fromkeys(r.input for r in rules)
    ]
    return tuple(out)


def _returns(name: str, *taken: Rule) -> tuple[Rule, ...]:
    """The rules of a return: read at the ingress, ignored while the kernel builds a context (a steer left its wait)."""
    return (*(replace(r, guard=_RESUMED) for r in taken), Rule(name, guard=f"not ({_RESUMED})", out="'none'"))


MACHINE = load("dp_scheduler")


def _moves(machine: Machine = MACHINE):
    """Every ``(input, phase before, move)`` the table has for a running kernel, over the states it reaches."""
    graph = machine.reachable()
    for state in graph.states:
        if machine.env(state)["ctrl"] != "running":
            continue  # a paused or a stopped kernel takes no event of the scheduler
        for inp in machine.inputs:
            if machine.in_scope(state, inp.name):
                move: Move = machine.step(state, inp.name)
                yield inp, state[0], move


def edges(machine: Machine = MACHINE) -> frozenset[tuple[str, str]]:
    """The scheduler's edges: the phase a step leaves, each phase it crosses, the phase it rests in."""
    out: set[tuple[str, str]] = set()
    for inp, before, move in _moves(machine):
        if inp.name in ANYWHERE:
            continue
        path = (before, *move.via, move.state[0])
        out |= {(a, b) for a, b in zip(path, path[1:], strict=False) if a != b}
    return frozenset(out)


def step_table(machine: Machine = MACHINE) -> dict[tuple[str, str], frozenset[str]]:
    """What one step may do to the phase, by kind of event and phase before; a pair not listed leaves it alone."""
    found: dict[tuple[str, str], set[str]] = {}
    for inp, before, move in _moves(machine):
        if inp.name not in (*ANYWHERE, *REFUSED):
            found.setdefault((inp.event, before), set()).add(move.state[0])
    return {key: frozenset(after) for key, after in found.items() if after != {key[1]}}


def ends_anywhere(machine: Machine = MACHINE) -> frozenset[str]:
    return frozenset(machine.input(i).event for i in ANYWHERE)


# ---- the variants of the table for patterns that do not follow ReAct's loop ------------------------------------------


def _without(machine: Machine, *inputs: str) -> tuple[Rule, ...]:
    return tuple(r for r in machine.rules if r.input not in inputs)


def single_pass(machine: Machine = MACHINE) -> Machine:
    """A pattern that asks the model once and answers whatever it says (``single_pass``, ``plan_execute``): a model
    that asks for a tool ends the turn with an answer; no tool call is ever made, so no tool return is fed."""
    gone = (
        "llm_tool",
        "llm_tool_held",
        "tool_result",
        "tool_error",
        "hitl_allow",
        "hitl_schedule",
        "hitl_skip",
        "hitl_block",
        "hitl_terminate",
        "ctx_held",
        "steer_held",
        "late",
    )
    rules = _without(machine, *gone)
    rules += _running(*_returns("llm_tool", Rule("llm_tool", set=_IDLE, out="'answer'")))
    inputs = tuple(i for i in machine.inputs if i.name not in (*gone[1:],))
    return replace(machine, name="dp_scheduler_single_pass", inputs=inputs, rules=rules)


def common(machine: Machine = MACHINE) -> Machine:
    """What every pattern does the same way, whatever it asks for after the context: the entry (a user turn starts
    one, a steer starts one from idle, a second user text while busy is not a turn), a return nobody waits for, and
    the lifecycle (pause, resume, abort). The context is never given, so the table stays where the pattern's own
    choice of call would begin."""
    keep = ("user", "user_fails", "steer", "stale", "hitl_unknown", "pause", "resume", "abort")
    return replace(
        machine,
        name="dp_scheduler_common",
        inputs=tuple(i for i in machine.inputs if i.name in keep),
        # a pattern's NoOps are folded away here, so an answer nobody asked for says nothing at all
        rules=tuple(
            replace(r, out="'none'") if r.input == "hitl_unknown" else r for r in machine.rules if r.input in keep
        ),
    )


#: The variant of the table a registered pattern is checked against; any other pattern is checked against ``common``.
VARIANTS = {
    "react": lambda: MACHINE,
    "single_pass": single_pass,
    "plan_execute": single_pass,
}
