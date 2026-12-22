#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tables of the kernel (``kernel.yaml``), as functions.

An event of the table reads a few facts of the state (``reads``) and its rows are tried in order: the first row whose
guards hold gives a :class:`Move`: the next lifecycle state, the steps to carry out and what to send. The table changes
nothing and calls nothing. The code that carries a move out (the orchestrator for a lifecycle event or a steer,
``egress_gate`` for a call that leaves, ``ingress_step`` for a result that comes back) only does the steps, in the order
of the row, and sends what the row says.

A move is a function of its facts alone, so :func:`decide` remembers it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple

from mas.runtime.kernel.types import LifecycleState
from mas.runtime.machines import claims, trace
from mas.runtime.machines import spec as _spec
from mas.runtime.schema.egress import EgressSymbol

TABLE_FILE = Path(__file__).with_name("kernel.yaml")

#: A fact that is a yes or a no, as the word a row reads.
YES = {True: "yes", False: "no"}
#: The word of a kind of call, for the fact ``op`` (a kind with no word is a model call).
OPS = {"LLM_CALL": "llm", "TOOL_CALL": "tool", "MEMORY_OP": "memory", "TRANSPORT_MSG": "transport"}
#: Every fact a row may read, and the values it may have.
FACTS: dict[str, frozenset[str]] = {
    "ctrl": frozenset(s.name.lower() for s in LifecycleState),
    "phase": frozenset({"idle", "busy"}),
    "hold": frozenset({"pending", "none"}),
    "scheduled": frozenset({"none", "call"}),
    "op": frozenset({"llm", "tool", "memory", "transport"}),
    "listed": frozenset({"yes", "no"}),
    "hitl_blocked": frozenset({"yes", "no"}),
    "decision": frozenset(
        {"allow", "log", "modify", "hitl", "block", "terminate", "skip", "blacklist", "retry", "failed"}
    ),
    "retries": frozenset({"left", "spent"}),
    "late": frozenset({"yes", "no"}),
    "valid": frozenset({"yes", "no"}),
    "action": frozenset({"allow", "hitl", "retry", "backtrack", "block", "terminate", "blacklist", "skip", "failed"}),
    "kind": frozenset({"tool_result", "other"}),
    "unnamed": frozenset({"yes", "no"}),
    "inflight": frozenset({"yes", "no"}),
    "waiting": frozenset({"yes", "no"}),
    "finish": frozenset({"preempted", "replaced", "done"}),
    "queued": frozenset({"yes", "no"}),
    "passed": frozenset({"yes", "no"}),
    "started": frozenset({"yes", "no"}),
    "held": frozenset({"none", "call", "result"}),
    "resolution": frozenset({"allow", "verified", "block", "skip", "terminate", "other"}),
    "tools": frozenset({"none", "one", "many"}),
    "parallel": frozenset({"yes", "no"}),
    "outcome": frozenset({"error", "held", "next"}),
    "kept": frozenset({"none", "stricter", "milder"}),
    "pending": frozenset({"yes", "no"}),
    "evaluate": frozenset({"yes", "no"}),
    "then": frozenset({"pattern", "evaluate", "none"}),
    "stage": frozenset({"begin", "end"}),
    "was": frozenset({"created", "active", "paused", "checkpointing", "terminated"}),
    "arrival": frozenset({"input", "answer", "approval", "other"}),
    "lone": frozenset({"yes", "no"}),
}

#: Per event: the facts it reads, in the order of a key.
EVENTS: dict[str, tuple[str, ...]] = {
    "pause": ("ctrl", "phase", "hold"),
    "resume": ("ctrl", "phase", "hold"),
    "abort": ("ctrl", "phase", "hold"),
    "steer": ("ctrl", "phase", "hold"),
    "abandon": (),
    "route": ("ctrl", "arrival", "phase", "lone"),
    "fault": ("phase",),
    "egress": ("scheduled", "ctrl", "op", "listed", "hitl_blocked"),
    "verdict": ("decision", "op", "retries"),
    "send": ("decision",),
    "ingress": ("late",),
    "checked": ("valid",),
    "judged": ("action", "op", "retries", "kind"),
    "accept": ("unnamed", "inflight"),
    "settle": ("waiting", "finish", "kind", "queued"),
    "passed": ("passed", "queued"),
    "started": ("started", "then"),
    "answer": ("held", "resolution", "pending", "evaluate"),
    "skipped": ("queued", "waiting"),
    "deferred": ("held", "kept"),
    "batch": ("tools", "parallel"),
    "member": ("outcome",),
    "checkpoint": ("stage", "was"),
}
#: The class that carries out the rows of each event it names (see :class:`Carrier`).
CARRIED: dict[str, type[Carrier]] = {}


class Move(NamedTuple):
    """One row's answer: the lifecycle state after (None: unchanged), the steps, what is sent."""

    ctrl: LifecycleState | None
    do: tuple[str, ...]
    out: tuple[str, ...]
    row: str = ""  # the name of the row, ``<event>.<number>`` (counted from 1): what ``machine_step`` says


_Row = tuple[tuple[tuple[int, frozenset[str]], ...], Move]
_table: dict[str, tuple[_Row, ...]] = {}
_memo: dict[tuple[str, ...], Move] = {}
memo = _memo  # what the carriers read first: a move already decided is one lookup


class Carrier:
    """What carries out the rows of the events it names: a step is a method ``do_<step>``, a word it sends is
    ``say_<word>``. A step that returns a key names the row that follows. The steps and words of a class are found
    once, when it is made, and the table adds the ones it writes itself (``steps`` and ``words`` of ``kernel.yaml``);
    :func:`_compile` refuses a row that names one it has not."""

    steps: dict[str, Any] = {}
    words: dict[str, Any] = {}
    coded: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())  # the steps and words that are methods

    def __init__(self, q: Any, run: Any = None, config: Any = None) -> None:
        self.q, self.run, self.config = q, run, config
        self.out: list[EgressSymbol] = []

    error: BaseException | None = None  # what a plugin raised, for the words that say it

    @property
    def error_text(self) -> str:
        return str(self.error) or type(self.error).__name__

    def perform(self, name: str) -> None:
        """Do a step of the table by its name, outside a row (the driver fails governance this way)."""
        if not _table:
            _load()
        self.steps[name](self)

    def __init_subclass__(cls, events: tuple[str, ...] = ()) -> None:
        spaces = [vars(klass) for klass in reversed(cls.__mro__)]
        cls.steps = {n[3:]: f for space in spaces for n, f in space.items() if n.startswith("do_")}
        cls.words = {n[4:]: f for space in spaces for n, f in space.items() if n.startswith("say_")}
        cls.coded = (frozenset(cls.steps), frozenset(cls.words))
        CARRIED.update(dict.fromkeys(events, cls))

    def carry(self, *key: str) -> None:
        """Do the steps of the row ``key`` names (the event and its facts) in order, then send what it says."""
        move = memo.get(key) or decide(*key)
        if _spec._observer is not None:  # off: this one read; on: the row that fires is an event (``machine_step``)
            trace.row(key, move)
        if move.ctrl is not None:
            self.q.ctrl = move.ctrl
        steps = self.steps
        for name in move.do:
            following = steps[name](self)
            if following is not None:
                self.carry(*following)
        for word in move.out:
            self.words[word](self)


class Checkpoint(Carrier, events=("checkpoint",)):
    """The row of ``checkpoint`` decides alone (no state of the kernel moves): see :func:`checkpoint_status`."""


def checkpoint_status(stage: str, was: str) -> str:
    """The status a session takes when a checkpoint of it ``begin``s or ``end``s (the table ``checkpoint``): where
    ``was`` is the status before it began. The row that fires is observed like any other."""
    was = str(getattr(was, "value", was))
    Checkpoint(None).carry("checkpoint", stage, was)
    word = decide("checkpoint", stage, was).out[0]
    return was if word == "keep" else word


def _word(value: Any) -> str:
    """A word of the table (YAML reads an unquoted ``yes`` as true)."""
    return ("yes" if value else "no") if isinstance(value, bool) else str(value)


def _tabled(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, frozenset[str]]]:
    """The steps and the words the table writes itself (``steps``, ``words``: ``mas.runtime.kernel.actions``), and what
    each step writes. A name a carrier also has as a method is refused."""
    from mas.runtime.kernel import actions
    from mas.runtime.kernel.state import _STORES

    fns = actions.load_functions(data.get("functions") or {})
    steps, writes = actions.compile_steps(data.get("steps") or {}, fns, _STORES)
    words = actions.compile_words(data.get("words") or {}, fns)
    for klass in set(CARRIED.values()):
        if clash := (set(steps) & klass.coded[0]) | (set(words) & klass.coded[1]):
            raise ValueError(f"kernel.yaml: {sorted(clash)} are in the table and in {klass.__name__}")
    return steps, words, writes


def _compile(data: dict[str, Any]) -> dict[str, tuple[_Row, ...]]:
    if data.get("schema") != "kernel/v1":
        raise ValueError("kernel.yaml: the schema is not kernel/v1")
    out: dict[str, tuple[_Row, ...]] = {}
    tabled_steps, tabled_words, writes = _tabled(data)
    for klass in set(CARRIED.values()):  # a step of the table is a step of every carrier
        klass.steps, klass.words = {**klass.steps, **tabled_steps}, {**klass.words, **tabled_words}
    for event, rows in data["events"].items():
        if event not in EVENTS:
            raise ValueError(f"kernel.yaml: the kernel has no event {event}")
        reads = EVENTS[event]
        carrier = CARRIED.get(event)
        if carrier is None:
            raise ValueError(f"kernel.yaml: no class carries out the event {event}")
        known = (set(carrier.steps), set(carrier.words))
        compiled: list[_Row] = []
        for number, row in enumerate(rows, start=1):
            guards = []
            for key, want in (row.get("when") or {}).items():
                values = frozenset(_word(v) for v in (want if isinstance(want, list) else [want]))
                if key not in reads or not values <= FACTS[key]:
                    raise ValueError(f"kernel.yaml: event {event} reads {key}={sorted(values)}, which is not a state")
                guards.append((reads.index(key), values))
            do, sent = tuple(row.get("do", ())), tuple(row.get("out", ()))
            if not set(do) <= known[0] or not set(sent) <= known[1]:
                raise ValueError(f"kernel.yaml: event {event} has a step or an output the kernel does not know")
            ctrl = LifecycleState[str(row["ctrl"]).upper()] if "ctrl" in row else None
            compiled.append((tuple(guards), Move(ctrl, do, sent, f"{event}.{number}")))
        if compiled[-1][0] or any(not g for g, _ in compiled[:-1]):
            raise ValueError(f"kernel.yaml: event {event} must end with one row that always holds, and only that one")
        out[event] = tuple(compiled)
    if broken := claims.problems(data, out, EVENTS, FACTS) + actions_writes(data, writes):  # a broken claim: refused
        raise ValueError("kernel.yaml: " + "; ".join(broken))
    return out


def actions_writes(data: dict[str, Any], writes: dict[str, frozenset[str]]) -> list[str]:
    from mas.runtime.kernel import actions

    return actions.check_writes(data.get("claims") or {}, writes)


def events() -> frozenset[str]:
    """The names of the events of the table."""
    if not _table:
        _load()
    return frozenset(_table)


def _load() -> None:
    from mas.runtime.kernel import egress_gate, hitl_step, ingress_step, orchestrator, parallel_tools  # noqa: F401
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    data = safe_yaml_load(TABLE_FILE.read_text(encoding="utf-8"))
    _table.update(_compile(data))
    trace.KERNEL_VERSION[0] = str(data.get("version", ""))


def decide(*key: str) -> Move:
    """The first row of an event that holds for these facts. ``key`` is the name of the event, then the values of the
    facts it reads, in the order of ``EVENTS``."""
    move = _memo.get(key)
    if move is None:
        if not _table:
            _load()
        event, facts = key[0], key[1:]
        for guards, candidate in _table[event]:
            if all(facts[i] in values for i, values in guards):
                move = _memo[key] = candidate
                break
        else:
            raise AssertionError("unreachable: the last row of an event always holds")
    return move
