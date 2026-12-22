#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Running the tables of an importer on a kernel: what the runtime's policy set does not know about documents.

The runtime offers the scheduler's hooks to the ``machine/v1`` tables it is given and nothing else. Documents ask for a
little more, and that is all here, built on the public API of the policy set (``add``, ``offer``, ``encode``,
``decode``) and of the governance chain:

* a **case**: a process followed once for each value of an argument of the call (``order``). Each case is one more
  table of the set, named ``<table>@<case>``, opened on the first call that names it, so the checkpoint of the kernel
  keeps and puts back each one as it does any table. A call that names no usable case, or one more than
  :data:`MAX_CASES`, is blocked;
* the numbers a table reads of a call (its ``digest``, a number argument ``args_<name>``), given as the fact ``params``;
* who answered a held call (``approver``, ``roles``) and which call it was, given to ``dp_scheduler.resolved`` by a
  governance plugin that refuses a yes a table refuses.

Use :func:`attach` on a kernel, then ``kernel.add_policy(table)`` for each of :func:`tables_of`.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mas.runtime.boundary.gov.plugin import GovernancePluginChain, egress_from_config
from mas.runtime.contracts.policy_importer import PolicyImporter
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.machines.policy import STRICTNESS, Facts, PolicySet, compile_when
from mas.runtime.machines.spec import Machine, from_dict
from mas.runtime.spec.yaml_errors import safe_yaml_load

if TYPE_CHECKING:
    from mas.runtime.boundary.gov.policy import EgressIntentView
    from mas.runtime.kernel.config import KernelConfig

#: A document is read whole; a customer's policy is not megabytes, and an alias bomb is not a policy.
MAX_DOCUMENT_BYTES = 1_000_000
#: A table that follows cases keeps at most this many; a call that would open one more is blocked.
MAX_CASES = 10_000
#: What a number argument that is not a whole number >= 0 is counted as, so a limit on a total refuses what follows.
HUGE = 10**15
_CALL, _RESOLVED = "dp_scheduler.call", "dp_scheduler.resolved"
_ANSWER_OF_RESOLUTION = {"ALLOW": "allow", "SCHEDULE": "allow"}
_VERDICT = {"block": GovDecision.BLOCK, "end": GovDecision.TERMINATE}


def read_document(path: str | Path) -> Mapping[str, Any]:
    """A policy or workflow document: a YAML or JSON(-LD) file holding a mapping, or an XML file (``{"xml": text}``)."""
    path = Path(path)
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ValueError(f"{path}: a document is at most {MAX_DOCUMENT_BYTES} bytes")
    text = path.read_text(encoding="utf-8")
    if text.lstrip().startswith("<"):  # XML (BPMN): handed whole to the importer, whose parser is the one that reads it
        return {"xml": text}
    data = safe_yaml_load(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a document is a mapping")
    return data


#: What a stock policy set reads of a table: asking a ``Table`` for it means the kernel was not given :func:`attach`.
_MACHINE_ATTRS = frozenset({"name", "vetoes", "inputs", "effects", "params", "initial", "run", "encode", "decode"})


class NotAttached(ValueError):
    """A table of an importer was given to a kernel that does not run importers' tables."""


@dataclass(frozen=True)
class Table:
    """A table an importer wrote, read and checked as a hand-written one is, and the case it is followed by (or "")."""

    machine: Machine
    spec: Mapping[str, Any] = field(compare=False, default_factory=dict)
    case: str = ""

    def __getattr__(self, name: str) -> Any:
        if name in _MACHINE_ATTRS:  # a stock PolicySet reading it as a Machine
            raise NotAttached(
                f"this table was written by an importer: call attach(kernel) before kernel.add_policy(table) ({name!r})"
            )
        raise AttributeError(name)


def table_of(mapping: Mapping[str, Any], *, check: bool = True) -> Table:
    """One mapping of ``compile``: ``case`` (the one key that is not ``machine/v1``) is read here, the rest by the
    loader, and the table checked (``check=False``: the kit, which states each problem itself)."""
    body = dict(mapping)
    case = str(body.pop("case", ""))
    if case and not case.isidentifier():
        raise ValueError(f"case: {case!r} is not the name of an argument")
    machine = from_dict(body)
    return Table(machine.check() if check else machine, body, case)


def tables_of(importer: PolicyImporter, document: Mapping[str, Any]) -> list[Table]:
    """The tables of ``document``, each read and checked as a hand-written one is (well formed, total, in domain)."""
    return [table_of(t) for t in importer.compile(document)]


def call_digest(facts: Facts) -> int:
    """A whole number that stands for the call (its tool and arguments), what a human's yes is bound to. Never 0."""
    text = json.dumps([facts.get("tool", ""), facts.get("args", {})], sort_keys=True, default=str)
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:6], "big") + 1


def _amount(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        return HUGE
    return min(math.ceil(value), HUGE)


def _case_of(facts: Facts, argument: str) -> str | None:
    args = facts.get("args")
    value = args.get(argument) if isinstance(args, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, str | int) or not str(value) or len(str(value)) > 200:
        return None
    return str(value)


class _Slot(Mapping[str, tuple]):
    """The one state a table reads and writes, for the case it is pointed at (``full``).

    It is kept in the states of the whole set under ``<table>@<case>``, so a kernel that snapshots and restores
    ``states`` covers it. A case with no entry is at its initial state."""

    def __init__(self, states: dict[str, Any], table: Machine) -> None:
        self.states, self.table, self.full = states, table, ""

    def __getitem__(self, name: str) -> Any:
        return self.states.get(self.full, self.table.initial())

    def __setitem__(self, name: str, value: Any) -> None:
        self.states[self.full] = value

    def __iter__(self) -> Iterator[str]:
        return iter((self.table.name,))

    def __len__(self) -> int:
        return 1


class _States(dict):
    """The states of the set. Putting back a snapshot (what a kernel does when a step is undone) also forgets the cases
    that were opened after the snapshot was taken."""

    owner: ImportedPolicies

    def update(self, saved: Any = (), **more: Any) -> None:  # type: ignore[override]
        saved = dict(saved, **more)
        for name in [n for n in self if "@" in n and n not in saved]:
            del self[name]
        super().update(saved)
        self.owner._recount()


@dataclass
class _Family:
    """A table followed by case: the table, when each of its inputs listens, the policy set of that one table
    (pointed at the case of the offer through its slot) and the cases that hold a state."""

    table: Table
    listens: dict[str, list[Callable[[Facts], bool]]]
    rules: PolicySet
    slot: _Slot
    live: set[str] = field(default_factory=set)


def _strictest(*answers: str) -> str:
    return STRICTNESS[max(STRICTNESS.index(a) if a else -1 for a in answers)] if any(answers) else ""


class ImportedPolicies(PolicySet):
    """A policy set that also takes what an importer writes: tables followed by case, the numbers a table reads of a
    call, and the held call and the human's roles on ``dp_scheduler.resolved``. Tables and checkpoints are the
    runtime's own; this only adds tables to the set and facts to an offer.

    A table followed by case is the same table for every value of the argument: its state for a value is kept under
    ``<table>@<value>`` among the states of the set, and dropped when the case is back at its initial state, so only
    cases in progress are kept (and counted against :data:`MAX_CASES`). An offer reads and writes that one state."""

    def __init__(self, tables: Iterable[Table | Machine] = (), services: Mapping[str, Any] | None = None) -> None:
        super().__init__((), services)
        self.states = _States(self.states)
        self.states.owner = self
        self._families: dict[str, _Family] = {}
        self._wanted: set[str] = set()
        for t in tables:
            self.add(t)

    def add(self, machine: Table | Machine) -> None:  # type: ignore[override]
        table = machine if isinstance(machine, Table) else Table(machine)
        name = table.machine.name
        if "@" in name:
            raise ValueError(f"{name}: a table name has no '@'")
        self._wanted |= set(table.machine.params)
        if not table.case:
            super().add(table.machine)
            return
        if name in self.tables or name in self._families:
            raise ValueError(f"two policy tables are called {name}")
        listens: dict[str, list[Callable[[Facts], bool]]] = {}
        by_name = {i.name: i for i in table.machine.inputs}
        for src, dst, _answers in table.machine.vetoes:
            listens.setdefault(src, []).append(compile_when(by_name[dst.partition(".")[2]].when or "True"))
        if not listens:
            raise ValueError(f"{name}: it vetoes no transition, so nothing offers it a call")
        slot = _Slot(self.states, table.machine)
        rules = PolicySet([table.machine])
        rules.states = slot  # type: ignore[assignment]
        self._families[name] = _Family(table, listens, rules, slot)

    def offer(self, event: str, facts: Facts) -> str:
        if event == _RESOLVED and "tool" not in facts:
            return ""  # an answer that does not say which call it answers (the runtime's own plugin): nothing to bind
        facts = self._with_params(dict(facts))
        answers = [super().offer(event, facts)]
        for family in self._families.values():
            if any(m(facts) for m in family.listens.get(event, ())):
                answers.append(self._offer_case(family, event, facts))
        return _strictest(*answers)

    def _offer_case(self, family: _Family, event: str, facts: Facts) -> str:
        key = _case_of(facts, family.table.case)
        if key is None or (key not in family.live and len(family.live) >= MAX_CASES):
            return "block" if event == _CALL else ""  # a call that names no case is not let through
        machine = family.table.machine
        full = family.slot.full = f"{machine.name}@{key}"
        family.rules.services = self.services
        answer = family.rules.offer(event, facts)
        if self.states.get(full, machine.initial()) == machine.initial():  # nothing in progress: forget the case
            self.states.pop(full, None)
            family.live.discard(key)
        else:
            family.live.add(key)
        return answer

    def _recount(self) -> None:
        """Which cases hold a state, after a snapshot was put back."""
        for family in self._families.values():
            family.live = {n.partition("@")[2] for n in self.states if n.partition("@")[0] == family.table.machine.name}

    def _with_params(self, facts: dict[str, Any]) -> dict[str, Any]:
        """``facts`` with the fact ``params``: the numbers the tables ask of this call (see the runtime's ``offer``)."""
        args = facts.get("args")
        args = args if isinstance(args, Mapping) else {}
        params: dict[str, int] = {}
        for name in self._wanted:
            if name == "digest":
                params[name] = call_digest(facts)
            elif name.startswith("args_"):
                params[name] = _amount(args.get(name[5:]))
        if params:
            facts["params"] = params
        return facts

    def encode(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name, state in self.states.items():
            base = name.partition("@")[0]
            table = self.tables[name] if base == name else self._families[base].table.machine
            out[name] = table.encode(state)
        return out

    def decode(self, data: Mapping[str, Mapping[str, Any]]) -> None:
        """Put back what :meth:`encode` gave: the cases the checkpoint holds are in progress, any other is forgotten."""
        cases = {n: v for n, v in data.items() if "@" in n}
        for name in cases:
            base, _at, key = name.partition("@")
            if base not in self._families or not key:
                raise ValueError(
                    f"the checkpoint has the state of {name!r}, which is not a case of a table of this agent"
                )
        for name in [n for n in self.states if "@" in n]:
            del self.states[name]
        super().decode({n: v for n, v in data.items() if "@" not in n})
        for name, state in cases.items():
            self.states[name] = self._families[name.partition("@")[0]].table.machine.decode(state)
        self._recount()
        for family in self._families.values():
            if len(family.live) > MAX_CASES:
                raise ValueError(f"the checkpoint has more than {MAX_CASES} cases of {family.table.machine.name}")


class ImportedGovernance:
    """The governance plugin of :class:`ImportedPolicies`: it offers a human's answer to the tables with the held call
    it answers and who answered (``approver``, ``roles``: what the host that built the answer put in
    ``operator_context``), and refuses a yes a table refuses (someone without the role, or another call): the call is
    then blocked. The calls themselves are offered by the runtime's own policy plugin."""

    plugin_id = "imported-policy-tables"

    def __init__(self, policies: ImportedPolicies) -> None:
        self.policies = policies

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> tuple[Any, str, str]:  # noqa: ARG002
        return GovDecision.ALLOW, self.plugin_id, "the runtime's policy plugin offers the call"

    def evaluate_hitl_resolve(self, request: Any, resolve: Any) -> tuple[Any, str, str] | None:
        choice = getattr(resolve.resolution, "value", str(resolve.resolution))
        context = getattr(resolve, "operator_context", None) or {}
        roles = context.get("roles") or context.get("role") or []
        held = getattr(request, "context_data", None) or {}
        facts = {
            "answer": _ANSWER_OF_RESOLUTION.get(choice, choice.lower()),
            "tool": held.get("tool", ""),
            "args": dict(held.get("arguments") or {}),
            "approver": str(context.get("operator_id") or ""),
            "roles": [roles] if isinstance(roles, str) else [str(r) for r in roles],
        }
        answer = self.policies.offer(_RESOLVED, facts)
        if facts["answer"] == "allow" and answer in _VERDICT:
            return _VERDICT[answer], self.plugin_id, f"a policy table refuses this answer ({answer})"
        return None


class _Profile:
    plugin_id = "governance-profile"

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> tuple[Any, str, str]:
        return egress_from_config(intent, config=config)


def attach(kernel: Any) -> ImportedPolicies:
    """Make ``kernel`` run the tables of importers: its policy set becomes an :class:`ImportedPolicies` and its
    governance chain gets :class:`ImportedGovernance`. Call it before the first table is added (``add_policy``)."""
    if isinstance(kernel.policies, ImportedPolicies):
        return kernel.policies
    if kernel.policies.tables:
        raise ValueError("attach the importer's policy set before any policy table is added")
    policies = ImportedPolicies(services=kernel.policies.services)
    inner = kernel.config.egress_governance_plugin
    rest = list(inner.plugins) if isinstance(inner, GovernancePluginChain) else [inner or _Profile()]
    chain = GovernancePluginChain([ImportedGovernance(policies), *rest])
    kernel.policies = policies
    kernel.config = replace(kernel.config, egress_governance_plugin=chain)
    return policies
