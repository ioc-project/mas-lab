#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The design pattern machine as a model, and a recorded run checked against it.

``EDGES`` is the automaton of the design pattern scheduler (the dp phases and the edges between them). ``STEP`` says
what one kernel step may do to the phase for each kind of input. Both are read from the table of the scheduler machine
(``mas.testkit.machines.dp_scheduler``): the table the kernel is checked against by the ``machine_conformance`` kit, so
it is written once. ``schedule_problem`` is what a pattern's evaluation of a model reply may ask for next, for the
patterns that have a reference schedule (``react``, ``single_pass``, ``cot``).

A run exported by :func:`export` is a plain JSON file, so the same run can be replayed against another reference.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.schema.egress import InvokeEngineIo
from mas.testkit.machines import dp_scheduler

PHASES = dp_scheduler.PHASES
# The scheduler's edges: (from, to).
EDGES = dp_scheduler.edges()
# Between two steps the pattern rests in one of these. The others are crossed inside a step.
RESTING = frozenset(dp_scheduler.RESTING)
# What one step may do to the phase, by kind of input and phase before; any other pair leaves the phase alone.
STEP: dict[tuple[str, str], frozenset[str]] = dp_scheduler.step_table()
# Inputs that may end the turn, or leave it as it was, in any phase (the lifecycle's pause, resume and abort).
ENDS_ANYWHERE = dp_scheduler.ends_anywhere()

MODELS = ("react", "single_pass", "cot")


def reaches(src: str, dst: str) -> bool:
    """Is ``dst`` ``src`` or a phase the scheduler's edges lead to from it?"""
    seen, todo = {src}, [src]
    while todo:
        here = todo.pop()
        for a, b in EDGES:
            if a == here and b not in seen:
                seen.add(b)
                todo.append(b)
    return dst in seen


def step_problem(step) -> str:
    """Why this step is not one the scheduler allows, or ``""``."""
    kind = type(step.event).__name__
    before, after = step.before.value, step.after.value
    if after not in RESTING:
        return f"{kind} left the pattern in {after}, a phase that is only crossed inside a step"
    if kind in ENDS_ANYWHERE:
        allowed = {before, "IDLE"}
    else:
        allowed = STEP.get((kind, before), frozenset({before}))
    if after not in allowed:
        return f"{kind} moved {before} to {after}; allowed: {sorted(allowed)}"
    if not reaches(before, after):
        return f"{before} to {after} is not a path of the scheduler"
    return ""


def schedule_problem(model: str, step, config) -> str:
    """Whether what a pattern asked for after a matched model reply is what its model allows, or ``""``.

    ``react``: a tool call asks for a tool call, a delegation for a memory or transport call when those are enabled,
    a stop for nothing and ends the turn, a model call for another model call. ``single_pass``: whatever the reply
    says, nothing is asked and the turn ends.
    ``cot``: like ``react``, except that a stop before the last reflection pass asks for another model call.
    """
    event = step.event
    if type(event).__name__ != "EngineIoReturn" or event.response_kind != "MODEL_TEXT" or not step.matched:
        return ""
    asked = [sym.op for sym in step.egress if isinstance(sym, InvokeEngineIo)]
    nxt = event.next_step
    if model == "single_pass":
        return "" if not asked and step.after.value == "IDLE" else f"single_pass asked {asked} after {nxt}"
    if model == "cot" and nxt == "STOP" and step.cot_pass < config.max_cot_pass:
        return "" if asked == ["LLM_CALL"] else f"cot at pass {step.cot_pass} asked {asked} after STOP, not LLM_CALL"
    if nxt == "STOP":
        return "" if not asked and step.after.value == "IDLE" else f"{model} asked {asked} after STOP"
    if nxt == "LLM_CALL":
        return "" if asked == ["LLM_CALL"] else f"{model} asked {asked} after LLM_CALL, not LLM_CALL"
    if nxt == "TOOL_CALL":
        return "" if set(asked) <= {"TOOL_CALL"} else f"{model} asked {asked} after TOOL_CALL"
    if nxt == "DELEGATE":
        want = (
            ["MEMORY_OP"]
            if config.enable_memory_egress
            else ["TRANSPORT_MSG"]
            if config.enable_transport_egress
            else []
        )
        return "" if asked == want else f"{model} asked {asked} after DELEGATE, expected {want}"
    return ""


def export(name: str, pattern: str, model: str | None, config, steps) -> dict[str, Any]:
    """A run as JSON: what happened at each step, in the shape the specification side replays."""
    rows = []
    for st in steps:
        rows.append(
            {
                "kind": type(st.event).__name__,
                "ingress": st.event.model_dump(mode="json"),
                "dp_before": st.before.value,
                "expect_dp": st.after.value,
                "matched": st.matched,
                "cot_pass": st.cot_pass,
                "egress": [
                    {"kind": sym.kind.value, "op": getattr(sym, "op", "")} for sym in st.egress if hasattr(sym, "kind")
                ],
            }
        )
    return {
        "name": name,
        "pattern": pattern,
        "model": model,
        "config": {
            "max_cot_pass": config.max_cot_pass,
            "enable_memory_egress": config.enable_memory_egress,
            "enable_transport_egress": config.enable_transport_egress,
        },
        "steps": rows,
    }
