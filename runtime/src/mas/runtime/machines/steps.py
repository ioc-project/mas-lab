#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The steps of the scheduler specs, observed beside the kernel (a record, never a judge).

With ``engine.machine_events`` on, each ``RuntimeKernel.transition`` is followed by one question to the spec
``dp_scheduler`` (``dp_laws`` for a step it has no move for): from the state the kernel was in, which input of this
kind of event leads to the state the kernel is in now and to what it sent? That step is written as a ``machine_step``
event. A step no input explains writes nothing: whether a run kept to its specs is judged offline from the events
(``mas-ctl trace judge``), not while it runs. Nothing is changed by the observation: it only reads the kernel.

The state of the spec is read off the kernel (the phase ``q.dp``, the kind of call it waits on, the answer of a human
kept in a hold, the lifecycle ``q.ctrl``) the same way the kit reads it. The react pattern's steps are explained by
``dp_scheduler``, which states exactly what it does; a step the exact spec has no move for (several calls at once, calls
queued behind a held one, a result parked for a human, a pattern that decides the next phase itself) by ``dp_laws``,
the moves every pattern may make. :data:`JUDGED_BY` counts the steps each spec explained.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.machines import spec as _spec
from mas.runtime.machines import trace

JUDGED_BY: dict[str, int] = {}  # the spec that explained a step -> how many steps
CHECKED = [0]


_KINDS = {"LLM_CALL": "llm", "TOOL_CALL": "tool"}
_HOLD = {"ALLOW": "allowed", "SCHEDULE": "allowed", "SKIP": "skipped", "BLOCK": "blocked", "TERMINATE": "terminated"}
_OUT = {
    "RequestCtxAssembly": "ask_ctx",
    "EmitClientResponse": "answer",
    "EmitHitlRequest": "ask_human",
    "NoOp": "noop",
    "RaiseBoundaryError": "error",
}
_ENGINE = {"LLM_CALL": "call_llm", "TOOL_CALL": "call_tool"}


def project(q: Any) -> tuple[tuple | None, tuple]:
    """The state of the kernel as the two specs read it: ``dp_scheduler``'s (``None`` when the kernel is where that spec
    does not look: several calls at once, a result parked for a human) and ``dp_laws``'s, which is always there."""
    return _exact(q), _laws(q)


def _exact(q: Any) -> tuple[str, str, str, str] | None:
    ops = [_KINDS.get(str(w.op).split(".")[-1], "other") for w in q.outbound_waits]
    if "other" in ops or len(ops) > 1 or q.parallel_tool_batch or q.queued_tools:
        return None
    if any(h.is_ingress for h in q.hitl_holds.values()):
        return None
    hold = "none"
    for held in q.hitl_holds.values():
        hold = _HOLD.get(str((held.deferred or {}).get("resolution", "")).upper(), "held")
    return (q.dp.value, ops[0] if ops else "none", hold, str(q.ctrl.value).lower())


def _laws(q: Any) -> tuple[str, str, str, str, str]:
    waits = bool(q.outbound_waits or q.pending_tools_by_cid or q.parallel_tool_batch)
    return (
        q.dp.value,
        "some" if waits else "none",
        "yes" if q.queued_tools else "no",
        "yes" if q.hitl_holds else "no",
        str(q.ctrl.value).lower(),
    )


def say(egress: list) -> str:
    """What the kernel sent, as the spec names it (a run of the same word is one word)."""
    out = [
        _ENGINE.get(getattr(e, "op", ""), "call_other")
        if type(e).__name__ == "InvokeEngineIo"
        else _OUT.get(type(e).__name__, type(e).__name__)
        for e in egress
    ]
    out = [o for i, o in enumerate(out) if i == 0 or o != out[i - 1]]
    return "+".join(out) or "none"


def _same_output(said: str, spec_said: str, lifecycle: bool) -> bool:
    if said == spec_said:
        return True
    if lifecycle:
        return False
    said, spec_said = (w.removeprefix("noop+") for w in (said, spec_said))  # a step may start with a NoOp
    quiet = {"none", "noop"}  # a pattern may ignore an event with no egress or a NoOp
    return said == spec_said or (said in quiet and spec_said in quiet)


def _try(name: str, before: tuple, event: Any, said: str, after: tuple, candidates: list[str]) -> bool:
    """Whether some input of ``name`` explains the step (then it is written as an event)."""
    machine = _spec.load(name)
    lifecycle = type(event).__name__.startswith("Lifecycle")
    for cand in candidates:
        try:
            with trace.probing():
                nxt, out, _ = machine.run(before, cand)
        except _spec.Refusal:
            continue  # this move does not apply in the state the kernel was in
        if nxt == after and _same_output(said, str(out), lifecycle):
            trace.observe(machine, cand, before, nxt, out)  # the step that really happened: one event
            JUDGED_BY[name] = JUDGED_BY.get(name, 0) + 1
            return True
    return False


def observe(before: tuple[tuple | None, tuple], event: Any, egress: list, q: Any, plugin: Any = None) -> bool:
    """Write the step from ``before`` to the kernel's state now, if one input of a spec explains it."""
    kind = type(event).__name__
    said = say(egress)
    CHECKED[0] += 1
    exact_before, laws_before = before
    exact_after = _exact(q)
    if type(plugin).__name__ == "ReactPlugin" and exact_before is not None and exact_after is not None:
        machine = _spec.load("dp_scheduler")
        candidates = [i.name for i in machine.inputs if i.event == kind]
        if candidates and _try("dp_scheduler", exact_before, event, said, exact_after, candidates):
            return True
    laws = _spec.load("dp_laws")
    return _try("dp_laws", laws_before, event, said, _laws(q), [i.name for i in laws.inputs if i.event == kind])
