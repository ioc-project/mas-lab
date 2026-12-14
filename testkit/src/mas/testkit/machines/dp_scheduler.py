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
"""

from __future__ import annotations

from dataclasses import replace

from mas.testkit.machines.model import Input, Machine, Move, Rule, Var

PHASES = ("IDLE", "CTX_BUILD", "EGRESS_PENDING", "AWAITING_INGRESS", "EVALUATING")
RESTING = ("IDLE", "CTX_BUILD", "AWAITING_INGRESS")  # the phases a pattern rests in between two steps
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


def _answer(
    name: str, kept: str, power: int, now: dict[str, str], out: str, via: tuple[str, ...] = ()
) -> tuple[Rule, ...]:
    """A human's answer ``name``. A running kernel with the call held acts at once; a paused one keeps the answer in
    the hold when it is stricter than the one kept (``power`` is the answer's strictness: ``rank`` of a hold is
    compared with it); anything else is ignored."""
    acts = "ctrl == 'running' and hold == 'held'"
    keeps = f"ctrl == 'paused' and hold != 'none' and rank < {power}"
    return (
        Rule(name, guard=acts, set=now, out=out, via=via),
        Rule(name, guard=keeps, set={"hold": f"'{kept}'"}, out="'none'"),
        Rule(name, guard=f"not ({acts}) and not ({keeps})", out="'none'"),
    )


SP7 = ("kernel-invariants#7",)  # a user input or a steer starts a turn
SP10 = (
    "kernel-invariants#10",
    "kernel-invariants#2",
)  # every feed ends in an outcome; a turn ends clean
SP33 = ("kernel-invariants#33",)  # a block on a model call ends the turn with a recoverable error
SP6 = (
    "kernel-invariants#6",
    "kernel-invariants#23",
)  # a hold is kept by its request id and survives a pause
SPH = (
    "kernel-invariants#5",
    "kernel-invariants#36",
    "kernel-invariants#6",
)  # a human answer: applied once, the stricter one wins
SPAUSE = (
    "kernel-invariants#4",
    "kernel-invariants#8",
    "kernel-invariants#23",
    "kernel-invariants#27",
)
SPRESUME = (
    "kernel-invariants#5",
    "kernel-invariants#23",
)
SABORT = (
    "kernel-invariants#4",
    "kernel-invariants#34",
)

MACHINE = Machine(
    name="dp_scheduler",
    doc=__doc__.strip().splitlines()[0],
    vars=(
        Var("phase", RESTING, "IDLE"),
        Var("wait", ("none", "llm", "tool", "many"), "none"),
        Var("hold", ("none", "held", "allowed", "skipped", "blocked", "terminated"), "none"),
        Var("ctrl", ("running", "paused", "stopped"), "running"),
    ),
    derived=(
        (
            "rank",
            "0 if hold == 'none' else 1 if hold == 'held' else 2 if hold == 'allowed' "
            "else 3 if hold == 'skipped' else 4",
        ),
    ),
    observe=("phase", "wait", "hold", "ctrl"),
    inputs=(
        Input("user", "UserInputReceived", doc="the user's text starts a turn", spec=SP7),
        Input(
            "steer", "OperatorSteerReceived", where="phase == 'IDLE'", doc="an operator steer starts a turn", spec=SP7
        ),
        Input(
            "steer_mid",
            "OperatorSteerReceived",
            where="phase == 'AWAITING_INGRESS' and hold == 'none' and wait != 'many'",
            doc="an operator steer in the middle of a turn: the context is built again, the calls it waits on stay",
            spec=SP7,
        ),
        Input("ctx", "CtxAssemblyComplete", doc="the context is assembled", spec=SP10),
        Input(
            "ctx_blocked",
            "CtxAssemblyComplete",
            where="wait == 'none'",
            doc="governance blocks the first call",
            spec=SP33,
        ),
        Input("llm_stop", "EngineIoReturn", where="wait == 'llm'", doc="the model answers and stops", spec=SP10),
        Input("llm_tool", "EngineIoReturn", where="wait == 'llm'", doc="the model asks for a tool", spec=SP10),
        Input(
            "llm_tool_held",
            "EngineIoReturn",
            where="wait == 'llm' and phase == 'AWAITING_INGRESS'",
            doc="the model asks for a tool and governance holds the call for a human",
            spec=SP6,
        ),
        Input("llm_error", "EngineIoReturn", where="wait == 'llm'", doc="the model call fails", spec=SP10),
        Input(
            "tool_result",
            "EngineIoReturn",
            where="wait == 'tool' and hold == 'none'",
            doc="the tool returns",
            spec=SP10,
        ),
        Input(
            "tool_error",
            "EngineIoReturn",
            where="wait == 'tool' and hold == 'none'",
            doc="the tool call fails",
            spec=SP10,
        ),
        Input("stale", "EngineIoReturn", where="hold == 'none'", doc="a return whose id nobody waits for", spec=SP10),
        Input("hitl_allow", "HitlResolve", where="hold != 'none'", doc="a human lets the held call go", spec=SPH),
        Input(
            "hitl_schedule",
            "HitlResolve",
            where="hold != 'none'",
            doc="a human schedules the held call (an allow)",
            spec=SPH,
        ),
        Input(
            "hitl_skip",
            "HitlResolve",
            where="hold != 'none'",
            doc="a human skips the held call: the model is asked again",
            spec=SPH,
        ),
        Input("hitl_block", "HitlResolve", where="hold != 'none'", doc="a human blocks the held call", spec=SPH),
        Input("hitl_terminate", "HitlResolve", where="hold != 'none'", doc="a human ends the session", spec=SPH),
        Input(
            "hitl_unknown",
            "HitlResolve",
            doc="a human answers a request nobody holds: it changes nothing (and is logged by its id)",
            spec=("kernel-invariants#35",),
        ),
        Input("pause", "LifecyclePause", doc="the lifecycle pauses the turn", spec=SPAUSE),
        Input("resume", "LifecycleResume", doc="the lifecycle resumes it", spec=SPRESUME),
        Input("abort", "LifecycleAbort", doc="the lifecycle aborts it", spec=SABORT),
    ),
    rules=(
        *_running(
            Rule("user", guard="phase == 'IDLE'", set=_ASK, out="'ask_ctx'"),
            Rule("user", guard="phase != 'IDLE'", out="'none'"),
            Rule("steer", set=_ASK, out="'ask_ctx'"),
            Rule("steer_mid", set=_ASK, out="'ask_ctx'"),
            Rule(
                "ctx",
                guard="phase == 'CTX_BUILD'",
                set={"phase": "'AWAITING_INGRESS'", "wait": "'llm' if wait == 'none' else 'many'"},
                out="'call_llm'",
                via=("EGRESS_PENDING",),
            ),
            Rule("ctx", guard="phase != 'CTX_BUILD'", out="'none'"),
            Rule("ctx_blocked", guard="phase == 'CTX_BUILD'", set=_IDLE, out="'error'", via=("EGRESS_PENDING",)),
            Rule("ctx_blocked", guard="phase != 'CTX_BUILD'", out="'none'"),
            *_returns("llm_stop", Rule("llm_stop", set=_IDLE, out="'answer'", via=("EVALUATING",))),
            *_returns("llm_tool", Rule("llm_tool", set={"wait": "'tool'"}, out="'call_tool'", via=_EVAL_CALL)),
            Rule(
                "llm_tool_held",
                guard=_RESUMED,
                set={"wait": "'tool'", "hold": "'held'"},
                out="'ask_human'",
                via=_EVAL_CALL,
            ),
            Rule("llm_tool_held", guard=f"not ({_RESUMED})", out="'none'"),
            *_returns("llm_error", Rule("llm_error", set=_IDLE, out="'answer'")),
            *_returns("tool_result", Rule("tool_result", set={"wait": "'llm'"}, out="'call_llm'", via=_EVAL_CALL)),
            *_returns("tool_error", Rule("tool_error", set=_IDLE, out="'answer'")),
            Rule("stale", guard="wait == 'none' or phase == 'CTX_BUILD'", out="'none'"),
            Rule("stale", guard="wait != 'none' and phase != 'CTX_BUILD'", set=_IDLE, out="'error'"),
        ),
        # A human's answer: taken at once by a running kernel; kept, and acted on at the resume, by a paused one. The
        # stricter answer is kept (block or terminate over skip over approval); an equal or milder one is ignored.
        *_answer("hitl_allow", "allowed", 2, {"hold": "'none'"}, "'call_tool'", via=("EGRESS_PENDING",)),
        *_answer("hitl_schedule", "allowed", 2, {"hold": "'none'"}, "'call_tool'", via=("EGRESS_PENDING",)),
        *_answer("hitl_skip", "skipped", 3, {"hold": "'none'", "wait": "'llm'"}, "'noop+call_llm'"),
        *_answer("hitl_block", "blocked", 4, _IDLE, "'answer'"),
        *_answer("hitl_terminate", "terminated", 4, {**_IDLE, "ctrl": "'stopped'"}, "'noop'"),
        Rule("hitl_unknown", out="'noop' if ctrl == 'running' else 'none'"),
        # The lifecycle: a pause cancels what the kernel waits on and holds it (a call held for a human stays held); an
        # abort stops it for good. A resume applies the answer kept in the hold.
        Rule("pause", guard="ctrl == 'running' and hold == 'none'", set={**_IDLE, "ctrl": "'paused'"}, out="'noop'"),
        Rule("pause", guard="ctrl == 'running' and hold == 'held'", set={"ctrl": "'paused'"}, out="'noop'"),
        Rule("pause", guard="ctrl != 'running'", out="'none'"),
        Rule(
            "resume",
            guard="ctrl == 'paused' and (hold == 'none' or hold == 'held')",
            set={"ctrl": "'running'"},
            out="'noop'",
        ),
        Rule(
            "resume",
            guard="ctrl == 'paused' and hold == 'allowed'",
            set={"ctrl": "'running'", "hold": "'none'"},
            out="'noop+call_tool'",
        ),
        Rule(
            "resume",
            guard="ctrl == 'paused' and hold == 'skipped'",
            set={"ctrl": "'running'", "hold": "'none'", "wait": "'llm'"},
            out="'noop+call_llm'",
        ),
        Rule(
            "resume",
            guard="ctrl == 'paused' and hold == 'blocked'",
            set={**_IDLE, "ctrl": "'running'"},
            out="'noop+answer'",
        ),
        Rule(
            "resume",
            guard="ctrl == 'paused' and hold == 'terminated'",
            set={**_IDLE, "ctrl": "'stopped'"},
            out="'noop'",
        ),
        Rule("resume", guard="ctrl != 'paused'", out="'none'"),
        Rule("abort", guard="ctrl != 'stopped'", set={**_IDLE, "ctrl": "'stopped'"}, out="'noop'"),
        Rule("abort", guard="ctrl == 'stopped'", out="'none'"),
    ),
)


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
        if inp.name not in ANYWHERE:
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
    keep = ("user", "steer", "stale", "hitl_unknown", "pause", "resume", "abort")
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
