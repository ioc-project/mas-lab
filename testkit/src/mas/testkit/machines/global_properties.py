"""What must hold of a whole machine, whatever its rules: read off its reachable graph.

The conformance kit proves a table is the real object's behaviour. These properties say the table is the *right*
behaviour, in the words of the design documents, so a wrong table that the code was bent to match is still found:

* ``a turn ends``: from every reachable state a state with no turn in progress is reachable.
* ``nothing leaves while paused``: a paused machine that stays paused sends nothing (an answer, a call, a message).
* ``no message waits at an idle slot`` (``host_flow``): a queued message always has a turn that will take it.
* ``no message is lost or taken twice`` (``host_flow``): a message either begins a turn or is queued; only the end of a
  turn takes the queue, all of it, as one batch.
* ``a retry keeps the batch`` (``dp_batch_retry``): a retried call goes out once, with its own arguments, with the
  others: three engine calls for three tools, none dropped, none sent again.
* ``no call is lost`` (``dp_batch``): when the turn is idle no call is left in flight or queued, and a call in flight
  never survives a pause or an abort.
"""

from __future__ import annotations

from typing import Any

from mas.testkit.machines.model import Machine

QUIET = {"none", "noop"}


def _rows(machine: Machine) -> tuple[list[dict[str, Any]], list[tuple[int, str, int, str, bool]]]:
    graph = machine.reachable()
    return [dict(zip(machine.names, s, strict=True)) for s in graph.states], graph.edges


def _idle(name: str, state: dict[str, Any]) -> bool:
    if name == "host_flow":
        return state["slot"] == "idle"
    if "turn" in state:
        return state["turn"] == "idle"
    if "phase" in state:
        return state["phase"] == "IDLE"
    return True  # a machine with no turn (the timer inbox) has none to end


def problems(machine: Machine) -> list[str]:
    """Every property above that the machine's reachable graph breaks (empty when it keeps them all)."""
    states, edges = _rows(machine)
    name, bad = machine.name, []
    # a turn ends
    back: dict[int, set[int]] = {}
    for src, _, dst, _, ok in edges:
        if ok:
            back.setdefault(dst, set()).add(src)
    can_end = {i for i, s in enumerate(states) if _idle(name, s)}
    todo = list(can_end)
    while todo:
        for src in back.get(todo.pop(), ()):
            if src not in can_end:
                can_end.add(src)
                todo.append(src)
    bad += [f"{name}: a turn cannot end from {states[i]}" for i in range(len(states)) if i not in can_end][:3]
    # nothing leaves while paused
    if "ctrl" in machine.names:
        for src, inp, dst, out, ok in edges:
            if ok and states[src]["ctrl"] == "paused" and states[dst]["ctrl"] == "paused" and out not in QUIET:
                bad.append(f"{name}: {inp} while paused says {out!r}")
    if name == "host_flow":
        bad += [
            f"{name}: {s} has a message and no turn to take it" for s in states if s["queued"] and s["slot"] == "idle"
        ]
        for src, inp, dst, out, ok in edges:
            a, b = states[src], states[dst]
            if not ok:
                continue
            if inp in ("msg", "fire") and out not in ("none", "ignored", "unknown"):
                taken = a["slot"] == "idle" and b["slot"] == "active" and b["queued"] == a["queued"]
                held = a["slot"] == "active" and b["queued"] == a["queued"] + 1
                if not (taken or held):
                    bad.append(f"{name}: {inp} from {a} is neither a turn nor queued")
            if inp == "end" and a["slot"] == "active":
                if a["queued"] and not (b["queued"] == 0 and out == "batch"):
                    bad.append(f"{name}: the end of a turn does not take the whole queue from {a}")
            if inp not in ("end",) and b["queued"] < a["queued"]:
                bad.append(f"{name}: {inp} drops a queued message in {a}")
    if name == "dp_batch":
        for s in states:
            if s["turn"] == "idle" and {s["a"], s["h"], s["c"]} != {"gone"}:
                bad.append(f"{name}: a call is left when the turn is idle in {s}")
            if s["ctrl"] != "running" and "inflight" in (s["a"], s["c"]):
                bad.append(f"{name}: a call stays in flight while {s['ctrl']} in {s}")
    if name == "dp_batch_retry":
        for s in states:
            if s["args"] != "own":
                bad.append(f"{name}: a call of the batch carries another call's arguments in {s}")
            if (s["sent"] == 0) != (s["turn"] == "idle") or s["sent"] not in (0, 3):
                bad.append(f"{name}: a call was dropped or sent twice in {s}")
    return bad
