#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The offline trace judge: was this run one the table allows? It reads a trace and runs nothing.

Mode A reads the ``machine_step`` events a kernel wrote (``engine.machine_events``). For each kernel (``instance``) it
checks, step by step, that

1. the state before a step is the state after the one before it (the first is the initial state of the table),
2. the table, given that state and that input, goes to the state the event says and gives the output it says,
3. a step the table refuses was recorded as refused.

Mode B reads a run from a harness that wrote no ``machine_step`` (a trace of domain events). A mapping file says which
events are inputs of the table and which are outputs it must have asked for::

    machine: dp_scheduler
    inputs:
      - {event: user_input_received, input: user}
      - {event: llm_call_end, when: "finish == 'stop'", input: llm_stop}
      - {event: llm_call_end, input: [llm_tool, llm_tool_held]}   # a list: every path is tried
    outputs:
      - {event: llm_call_start, out: call_llm}

The judge keeps every state the run could be in and says ``consistent`` only if one path explains the whole run. Events
are value-free, so two paths that differ only by an unrecorded verdict are both tried. A run that never emits the
events the mapping needs is ``cannot judge``, never ``consistent``.

Which table: ``machines_loaded`` says the digest of the table each kernel ran. If it differs from the table given the
verdict is ``refused`` (unless ``force``: then the verdict says the table is ``unattested``); a run without
``machines_loaded`` is judged but called ``unattested``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from mas.runtime.machines.spec import Machine

OUTPUTS_NONE = frozenset({"none", "noop", ""})


@dataclass(frozen=True)
class Verdict:
    """``state``: consistent | inconsistent | refused | cannot_judge; ``line``: 1-based line of the first fault."""

    state: str
    detail: str
    machine: str
    sha256: str
    line: int | None = None
    attested: bool = True

    @property
    def ok(self) -> bool:
        return self.state == "consistent"

    def __str__(self) -> str:
        return self.detail


def read_events(lines: Iterable[str]) -> list[tuple[int, dict[str, Any]]]:
    """``(line number, event)`` for each line that is a JSON object; other lines are skipped."""
    out: list[tuple[int, dict[str, Any]]] = []
    for number, raw in enumerate(lines, start=1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            out.append((number, event))
    return out


def _attest(events: list[tuple[int, dict[str, Any]]], machine: Machine) -> tuple[bool, str]:
    """``(attested, why not)``: whether the run says it loaded this very table."""
    loaded = [e for _n, e in events if e.get("event") == "machines_loaded"]
    if not loaded:
        return False, "the run does not say which table it ran (no machines_loaded event)"
    digests = {m.get("sha256") for e in loaded for m in e.get("machines", ()) if m.get("name") == machine.name}
    if not digests:
        return False, f"the run does not say it ran {machine.name}"
    if machine.sha256 not in digests:
        return False, "the run loaded another version of the table: " + ", ".join(sorted(map(str, digests)))
    return True, ""


def _tuple(machine: Machine, env: Mapping[str, Any]) -> tuple:
    return tuple(env[name] for name in machine.names)


def _judge_steps(events: list[tuple[int, dict[str, Any]]], machine: Machine) -> Verdict | None:
    steps = [(n, e) for n, e in events if e.get("event") == "machine_step" and e.get("machine") == machine.name]
    if not steps:
        return None
    last: dict[str, tuple] = {}
    params = machine.params_for()
    for number, event in steps:
        instance = str(event.get("instance", ""))
        try:
            before, after = _tuple(machine, event["before"]), _tuple(machine, event["after"])
        except (KeyError, TypeError):
            return Verdict(
                "inconsistent",
                f"inconsistent at line {number}: the step does not say its variables",
                machine.name,
                machine.sha256,
                number,
            )
        expected = last.get(instance, machine.initial())
        if before != expected:
            return Verdict(
                "inconsistent",
                f"inconsistent at line {number}: after the step before it the machine was in {machine.env(expected)}, "
                f"the event says it was in {event['before']}",
                machine.name,
                machine.sha256,
                number,
            )
        try:
            got, out, accepted = machine.run(before, str(event["input"]), params)
        except (KeyError, ValueError) as exc:
            return Verdict(
                "inconsistent", f"inconsistent at line {number}: {exc}", machine.name, machine.sha256, number
            )
        if bool(event.get("accepted", True)) != accepted:
            return Verdict(
                "inconsistent",
                f'inconsistent at line {number}: input "{event["input"]}" was recorded '
                f"{'accepted' if event.get('accepted', True) else 'refused'}, the table says it is "
                f"{'accepted' if accepted else 'refused'}",
                machine.name,
                machine.sha256,
                number,
            )
        if got != after or str(out) != str(event.get("out")):
            return Verdict(
                "inconsistent",
                f'inconsistent at line {number}: after step "{event["input"]}" the machine went from {event["before"]} '
                f"to {event['after']} saying {event.get('out')!r}; the table says {machine.env(got)} saying {out!r}",
                machine.name,
                machine.sha256,
                number,
            )
        last[instance] = after
    return Verdict("consistent", f"{len(steps)} steps", machine.name, machine.sha256)


def _split(out: str) -> list[str]:
    return [part for part in out.split("+") if part not in OUTPUTS_NONE]


def _judge_mapping(events: list[tuple[int, dict[str, Any]]], machine: Machine, mapping: Mapping[str, Any]) -> Verdict:
    from mas.runtime.machines.policy import compile_when

    inputs = [
        (
            str(m["event"]),
            compile_when(str(m["when"])) if m.get("when") else None,
            [m["input"]] if isinstance(m["input"], str) else list(m["input"]),
        )
        for m in mapping.get("inputs", ())
    ]
    outputs = {str(m["event"]): str(m["out"]) for m in mapping.get("outputs", ())}
    params = machine.params_for()
    configs: set[tuple[tuple, tuple[str, ...]]] = {(machine.initial(), ())}
    seen_any = False
    for number, event in events:
        name = str(event.get("event") or event.get("kind") or "")
        candidates: list[str] | None = None
        for wanted, when, names in inputs:
            if wanted == name and (when is None or when(event)):
                candidates = names
                break
        if candidates is not None:
            seen_any = True
            nxt: set[tuple[tuple, tuple[str, ...]]] = set()
            for state, pending in configs:
                for candidate in candidates:
                    got, out, accepted = machine.run(state, candidate, params)
                    if accepted:
                        nxt.add((got, (*pending, *_split(str(out)))))
            if not nxt:
                return Verdict(
                    "inconsistent",
                    f'inconsistent at line {number}: no path of the table takes "{name}" here ({"/".join(candidates)})',
                    machine.name,
                    machine.sha256,
                    number,
                )
            configs = nxt
        elif name in outputs:
            seen_any = True
            want = outputs[name]
            nxt = {
                (state, (*pending[: pending.index(want)], *pending[pending.index(want) + 1 :]))
                for state, pending in configs
                if want in pending
            }
            if not nxt:
                return Verdict(
                    "inconsistent",
                    f'inconsistent at line {number}: the table did not ask for "{want}" here, the run did',
                    machine.name,
                    machine.sha256,
                    number,
                )
            configs = nxt
    if not seen_any:
        return Verdict(
            "cannot_judge",
            "cannot judge: the run has none of the events the mapping needs",
            machine.name,
            machine.sha256,
        )
    return Verdict("consistent", "one path of the table explains the whole run", machine.name, machine.sha256)


def judge(
    events: Iterable[tuple[int, dict[str, Any]]],
    machine: Machine,
    *,
    mapping: Mapping[str, Any] | None = None,
    sha256: str = "",
    force: bool = False,
) -> Verdict:
    """Judge a run (``read_events`` of its trace) against ``machine``."""
    events = list(events)
    if sha256 and sha256 != machine.sha256:
        return Verdict(
            "refused",
            f"refused: the table is {machine.sha256}, not {sha256}",
            machine.name,
            machine.sha256,
            attested=False,
        )
    attested, why = _attest(events, machine)
    if not attested and not force and "another version" in why:
        return Verdict(
            "refused", f"refused: {why} (use --force to judge it anyway)", machine.name, machine.sha256, attested=False
        )
    verdict = _judge_steps(events, machine) if mapping is None else _judge_mapping(events, machine, mapping)
    if verdict is None:
        return Verdict(
            "cannot_judge",
            f"cannot judge: the run has no machine_step event for {machine.name} and no mapping was given",
            machine.name,
            machine.sha256,
            attested=attested,
        )
    note = "" if attested else f" (unattested table: {why})"
    if verdict.ok:
        text = f"consistent with {machine.name} (sha256 {machine.sha256}){note}: {verdict.detail}"
    else:
        text = verdict.detail + note
    return Verdict(verdict.state, text, verdict.machine, verdict.sha256, verdict.line, attested)
