#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Drive the machines again from the record of a run and reproduce its states.

``events.jsonl`` holds one ``machine_step`` for each step a table took: the table, the input, the state before and after
(the variables of the machine, never a message), what it said. :func:`replay` reads them back and, for each step, runs
the table of the same name from the recorded state with the recorded input. It must reach the recorded state and say
the recorded word; the state is hashed with the canonical form of the wire (``wire.digest``) so that two runs, on any
hash seed, are the same run when their hashes are. A row of the kernel table (``kernel.yaml``) has no state in its
event, only the input and the facts it read: it is checked by choosing the row again from those facts.

A table that takes numbers from its host (``params``) is run with the ones given in ``params``; the events do not
carry them (a step would pay for them), so without them its steps are only checked to follow each other. Nothing is
written and nothing is observed while replaying.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.machines import spec, trace, wire

KERNEL = trace.KERNEL


@dataclass
class Replay:
    """What a replay found. ``hashes`` is one chain per ``(instance, machine)``: each step folds the hash of its state
    after into the previous hash, so the last one stands for the whole sequence of states."""

    steps: int = 0  # machine_step events read
    driven: int = 0  # steps run again by their table and found the same
    unchecked: int = 0  # steps of a table with params nobody gave: only the chain was checked
    rows: int = 0  # rows of the kernel table chosen again from their facts
    gaps: int = 0  # steps that do not start where the last of the same table ended (other users of the table)
    problems: list[str] = field(default_factory=list)
    hashes: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems


def read(lines: Iterable[str]) -> list[dict[str, Any]]:
    """The ``machine_step`` events among the lines of an ``events.jsonl`` (``open(path)``: other events, and lines that
    are not events, are skipped). The module reads no file: the caller gives the lines."""
    out = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == trace.EVENT:
            out.append(event)
    return out


def _chain(previous: str, state: Any) -> str:
    return hashlib.sha256((previous + wire.digest(state)).encode()).hexdigest()


def replay(events: Iterable[Mapping[str, Any]], params: Mapping[str, tuple] | None = None) -> Replay:
    """Run the machines again over ``events`` (the ``machine_step`` events of a run, in order)."""
    from mas.runtime.kernel import control

    params = params or {}
    result = Replay()
    last: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        if event.get("event") != trace.EVENT:
            continue
        result.steps += 1
        name, where = str(event.get("machine")), str(event.get("instance", ""))
        key = (where, name)
        label = f"{where or '-'}/{name} step {result.steps}"
        if name == KERNEL:
            row = event.get("row")
            chosen = control.decide(str(event["input"]), *map(str, event.get("reads", ()))).row
            result.rows += 1
            if chosen != row:
                result.problems.append(f"{label}: the facts choose {chosen}, the run took {row}")
            after: Any = {"row": row}
        else:
            after = event["after"]
            try:
                machine = spec.load(name)
            except KeyError:
                result.problems.append(f"{label}: no machine {name!r}")
                continue
            names = [v.name for v in machine.vars]
            before = event["before"]
            if key in last and last[key] != before:
                result.gaps += 1
            if machine.params and name not in params:
                result.unchecked += 1
            else:
                problem = _drive(machine, names, event, params.get(name))
                result.driven += problem is None
                if problem:
                    result.problems.append(f"{label}: {problem}")
            last[key] = after
        result.hashes[f"{where}:{name}"] = _chain(result.hashes.get(f"{where}:{name}", ""), after)
    return result


def _drive(machine: spec.Machine, names: list[str], event: Mapping[str, Any], given: tuple | None) -> str | None:
    """``None`` when the table, run from the recorded state with the recorded input, ends where the run did."""
    try:
        start = tuple(event["before"][n] for n in names)
        with trace.probing():
            state, said, accepted = machine.run(start, str(event["input"]), given)
    except (KeyError, spec.Refusal) as exc:
        return f"the table cannot take this step ({exc})"
    after = dict(zip(names, state, strict=True))
    if after != event["after"]:
        return f"the table reaches {after}, the run reached {event['after']}"
    if str(said) != event["out"] or accepted != event["accepted"]:
        return f"the table says {str(said)!r} ({accepted}), the run said {event['out']!r} ({event['accepted']})"
    return None
