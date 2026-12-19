#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A debug run of the scheduler spec beside the kernel: every step the kernel takes must be a step the spec allows.

Off by default. With ``engine.verify_machines: true`` in the RuntimeEngine spec (or :func:`set_shadow`), each
``RuntimeKernel.transition`` is followed by one question to the spec ``dp_scheduler``: from the state the kernel was in,
does some input of this kind of event lead to the state the kernel is in now and to what it sent? When none does, the
step raises :class:`ShadowMismatch`, naming the event, the state before, the state after and what the spec would say.
Nothing is changed by the run: it only reads the kernel.

The state of the spec is read off the kernel (the phase ``q.dp``, the kind of call it waits on from
``q.outbound_waits``, the answer of a human kept in a hold, the lifecycle ``q.ctrl``) the same way the kit reads it.
Every step is judged, and nothing is let through. The react pattern's steps are held to ``dp_scheduler``, which states
exactly what it does. A step the exact spec has no move for (several calls at once, calls queued behind a held one, a
result parked for a human, a pattern that decides the next phase itself) is held to ``dp_laws``, the moves every
pattern may make. :data:`JUDGED_BY` counts the steps each spec judged.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.machines import spec as _spec
from mas.runtime.machines import trace

_default = [False]  # set by a test run (``--verify-machines``), never by the environment
JUDGED_BY: dict[str, int] = {}  # the spec that judged a step -> how many steps
CHECKED = [0]


class ShadowMismatch(AssertionError):
    """The kernel took a step the scheduler spec does not allow."""


def set_shadow(on: bool) -> bool:
    """Make every kernel of this process verify its steps (a test run's ``--verify-machines``); returns the old
    setting. A spec asks for it per agent with ``engine.verify_machines``."""
    old, _default[0] = _default[0], on
    return old


def enabled(config: Any = None) -> bool:
    return _default[0] or bool(getattr(config, "verify_machines", False))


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


def _try(name: str, before: tuple, event: Any, said: str, after: tuple, candidates: list[str]) -> list[str] | None:
    """``None`` when some input of ``name`` explains the step, else what each input would have done."""
    machine = _spec.load(name)
    lifecycle = type(event).__name__.startswith("Lifecycle")
    tried = []
    for cand in candidates:
        try:
            with trace.probing():
                nxt, out, _ = machine.run(before, cand)
        except _spec.Refusal:
            continue  # this move does not apply in the state the kernel was in
        if nxt == after and _same_output(said, str(out), lifecycle):
            trace.observe(machine, cand, before, nxt, out)  # the step that really happened: one event
            JUDGED_BY[name] = JUDGED_BY.get(name, 0) + 1
            return None
        tried.append(f"{cand} -> {machine.env(nxt)} says {out!r}")
    return tried


def check(before: tuple[tuple | None, tuple], event: Any, egress: list, q: Any, plugin: Any = None) -> None:
    """Ask the specs whether the step from ``before`` to the kernel's state now is one they allow."""
    kind = type(event).__name__
    said = say(egress)
    CHECKED[0] += 1
    exact_before, laws_before = before
    exact_after = _exact(q)
    tried: list[str] = []
    if type(plugin).__name__ == "ReactPlugin" and exact_before is not None and exact_after is not None:
        machine = _spec.load("dp_scheduler")
        candidates = [i.name for i in machine.inputs if i.event == kind]
        if candidates:
            tried = _try("dp_scheduler", exact_before, event, said, exact_after, candidates) or []
            if not tried:
                return
    laws = _spec.load("dp_laws")
    candidates = [i.name for i in laws.inputs if i.event == kind]
    more = _try("dp_laws", laws_before, event, said, _laws(q), candidates)
    if more is None:
        return  # the exact spec has no move for it (a governance end on a result, for one) and the laws allow it
    where = laws.env(laws_before), laws.env(_laws(q))
    mismatch = f"{kind}: the kernel went from {where[0]} to {where[1]} and sent {said!r}; "
    if tried:
        exact = _spec.load("dp_scheduler")
        mismatch += (
            f"the spec dp_scheduler allows (from {exact.env(exact_before)}): {'; '.join(tried)}; "
            f"and the spec dp_laws allows: {'; '.join(more)}"
        )
        raise ShadowMismatch(mismatch)
    raise ShadowMismatch(mismatch + f"the spec dp_laws allows: {'; '.join(more)}")
