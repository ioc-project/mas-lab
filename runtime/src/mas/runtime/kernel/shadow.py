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
A step the spec does not describe at all (several calls at once, a result parked for a human, another design pattern) is
counted in :data:`SKIPPED` with its reason; every other step is judged, and nothing else is let through.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.machines import spec as _spec
from mas.runtime.machines import trace

_default = [False]  # set by a test run (``--verify-machines``), never by the environment
SKIPPED: dict[str, int] = {}  # why a step was not judged -> how many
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


def project(q: Any) -> tuple[str, str, str, str] | None:
    """The state of the scheduler spec the kernel is in, or ``None`` when the kernel is where the spec does not look
    (several calls at once, a result parked for a human)."""
    ops = [_KINDS.get(str(w.op).split(".")[-1], "other") for w in q.outbound_waits]
    if "other" in ops or len(ops) > 1 or q.parallel_tool_batch or q.queued_tools:
        return None
    if any(h.is_ingress for h in q.hitl_holds.values()):
        return None
    hold = "none"
    for held in q.hitl_holds.values():
        hold = _HOLD.get(str((held.deferred or {}).get("resolution", "")).upper(), "held")
    return (q.dp.value, ops[0] if ops else "none", hold, str(q.ctrl.value).lower())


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


#: The patterns whose whole behaviour the spec ``dp_scheduler`` states. Another pattern decides the next phase itself (a
#: deterministic one goes from the context straight to a tool call) and is checked by the kit against its own table.
JUDGED = {"ReactPlugin"}


def check(before: tuple | None, event: Any, egress: list, q: Any, plugin: Any = None) -> None:
    """Ask the spec whether the step from ``before`` to the kernel's state now is one it allows."""
    if type(plugin).__name__ not in JUDGED:
        SKIPPED["another pattern"] = SKIPPED.get("another pattern", 0) + 1
        return
    machine = _spec.load("dp_scheduler")
    after = project(q)
    kind = type(event).__name__
    candidates = [i.name for i in machine.inputs if i.event == kind]
    if before is None or after is None:
        SKIPPED["outside the table"] = SKIPPED.get("outside the table", 0) + 1
        return
    if not candidates:
        SKIPPED[f"no input for {kind}"] = SKIPPED.get(f"no input for {kind}", 0) + 1
        return
    said = say(egress)
    CHECKED[0] += 1
    lifecycle = kind.startswith("Lifecycle")
    tried = []
    for name in candidates:
        with trace.probing():
            nxt, out, _ = machine.run(before, name)
        if nxt == after and _same_output(said, str(out), lifecycle):
            trace.observe(machine, name, before, nxt, out)  # the step that really happened: one event
            return
        tried.append(f"{name} -> {machine.env(nxt)} says {out!r}")
    raise ShadowMismatch(
        f"{kind}: the kernel went from {machine.env(before)} to {machine.env(after)} and sent {said!r}; "
        f"the spec dp_scheduler allows: {'; '.join(tried)}"
    )
