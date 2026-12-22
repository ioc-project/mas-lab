#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The policy importer conformance kit.

An importer reads a customer's policy or workflow document and writes ``machine/v1`` tables (``compile(document)``).
It is an untrusted generator, so the kit holds what it writes to what a hand-written table is held to: each table is
read by the runtime's own loader, is well formed and total, keeps the properties it declares, states each rule in
words (a property that names every input), joins only the scheduler's veto hooks, and answers what the importer's own
``EXAMPLES`` say it must. A construct it does not understand is refused by name (``UNSUPPORTED``), never ignored.

The kit has nothing to guess from: an importer that declares no example, no case or no unsupported document is
not checked, and that is a failure.

Run it from the command line, ``mas-ctl verify --plugin policy_importer odrl``, or in pytest::

    class TestMyImporter(PolicyImporterConformance):
        plugin_class = MyImporter
"""

from __future__ import annotations

import contextlib
import copy
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from unittest import mock

import pytest
from mas.library.standard.plugins.policy_import.hosting import ImportedPolicies, Table, table_of
from mas.runtime.machines import spec
from mas.runtime.machines.coupling import load_coupling
from mas.testkit.contracts.base import make_registry, run_all

INVARIANTS, invariant = make_registry()

HOOKS = ("dp_scheduler.call", "dp_scheduler.result", "dp_scheduler.resolved")


@dataclass
class PolicyImporterSubject:
    make: Callable[[], Any]
    name: str

    def importer(self) -> Any:
        return self.make()

    def examples(self) -> list[dict[str, Any]]:
        found = list(getattr(self.importer(), "EXAMPLES", None) or [])
        assert found, (
            "it declares no EXAMPLES: give documents it understands, each with the cases the tables must answer"
        )
        for ex in found:
            assert isinstance(ex.get("document"), dict), "an example has a `document` mapping"
            assert ex.get("cases"), "an example has `cases`: what the tables must answer, in order"
        return found

    def refused(self) -> list[dict[str, Any]]:
        found = list(getattr(self.importer(), "UNSUPPORTED", None) or [])
        assert found, (
            "it declares no UNSUPPORTED: give documents with a construct it must refuse, each naming `construct`"
        )
        return found

    def tables(self, document: dict[str, Any], importer: Any = None) -> list[dict[str, Any]]:
        return (importer or self.importer()).compile(copy.deepcopy(document))

    def parsed(self, document: dict[str, Any]) -> list[Table]:
        return [table_of(t, check=False) for t in self.tables(document)]

    def machines(self, document: dict[str, Any]) -> list[spec.Machine]:
        return [t.machine for t in self.parsed(document)]


@invariant("PI-01", "It declares a format, examples with cases, and documents it must refuse.")
def _declares(s: PolicyImporterSubject) -> None:
    fmt = getattr(s.importer(), "FORMAT", "")
    assert isinstance(fmt, str) and fmt, "it declares no FORMAT"
    s.examples()
    s.refused()


@invariant(
    "PI-02", "Every example compiles to tables that the runtime's loader reads and that are well formed and total."
)
def _well_formed(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        tables = s.tables(ex["document"])
        assert tables, "an example compiled to no table"
        for table in tables:
            assert isinstance(table, dict), f"it wrote a {type(table).__name__}, not a machine/v1 mapping"
            machine = table_of(table, check=False).machine
            bad = machine.problems()
            assert not bad, f"{machine.name}: {bad[0]}"


@invariant("PI-03", "Every table keeps the properties it declares, and each is stated in plain words.")
def _properties(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        for machine in s.machines(ex["document"]):
            assert machine.properties, f"{machine.name} declares no property: nothing restates its rules"
            for prop in machine.properties:
                assert len(prop.doc.split()) >= 4, f"{machine.name}: property {prop.name} has no sentence in words"
            broken = spec.check_properties(machine)
            assert not broken, broken[0]


@invariant("PI-04", "Every input of a table is named by a property, so no rule is left unstated.")
def _every_input_stated(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        for machine in s.machines(ex["document"]):
            text = " ".join(f"{p.when} {p.expr}" for p in machine.properties)
            for inp in machine.inputs:
                assert re.search(rf"'{re.escape(inp.name)}'", text), (
                    f"{machine.name}: no property names the input {inp.name!r}"
                )


@invariant("PI-05", "A table only joins the scheduler's offers as a veto, and the host's wiring accepts it.")
def _vetoes(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        machines = s.machines(ex["document"])
        for m in machines:
            assert m.vetoes, f"{m.name} vetoes nothing"
            assert not m.links and not m.carries and not m.effects, f"{m.name}: a table of a document only vetoes"
            for src, _dst, _answers in m.vetoes:
                assert src in HOOKS, f"{m.name}: {src} is not a hook a policy joins ({', '.join(HOOKS)})"
        wiring = load_coupling("host").assemble({m.name: m for m in machines}).problems()
        assert not wiring, wiring[0]
        ImportedPolicies(s.parsed(ex["document"]))  # the tables of the policy set read as the kernel reads them


def _run_cases(tables: list[Table], cases: list[dict[str, Any]]) -> None:
    rules = ImportedPolicies(tables)
    for n, case in enumerate(cases, 1):
        got = rules.offer(case["on"], copy.deepcopy(case["facts"]))
        assert got == case["answer"], (
            f"case {n} ({case['on']} {case['facts']}): answered {got!r}, not {case['answer']!r}"
        )


@invariant("PI-06", "The tables answer what the example's cases say, in order, from a fresh state.")
def _cases(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        _run_cases(s.parsed(ex["document"]), ex["cases"])


@invariant("PI-07", "A document with a construct it does not understand is refused, and the error names the construct.")
def _refuses_by_name(s: PolicyImporterSubject) -> None:
    for bad in s.refused():
        try:
            s.tables(bad["document"])
        except ValueError as exc:
            assert str(bad["construct"]) in str(exc), (
                f"it refused {bad['document']} without naming {bad['construct']!r}: {exc}"
            )
        else:
            raise AssertionError(f"it compiled a document that holds {bad['construct']!r}: the construct was ignored")


@invariant("PI-08", "A key it does not know, and an empty document, are refused: nothing is ignored.")
def _unknown_key(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        extra = {**ex["document"], "__nope__": 1}
        try:
            s.tables(extra)
        except ValueError as exc:
            assert "__nope__" in str(exc), f"it refused an unknown key without naming it: {exc}"
        else:
            raise AssertionError("it compiled a document with a key it does not know")
    try:
        s.tables({})
    except ValueError:
        return
    raise AssertionError("it compiled an empty document: silence is not a policy")


@invariant(
    "PI-09", "The same document gives the same tables from one importer and from another, and is left unchanged."
)
def _deterministic(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        doc = copy.deepcopy(ex["document"])
        first, second = s.importer(), s.importer()
        a = first.compile(doc)
        assert doc == ex["document"], "it changed the document it was given"
        assert a == first.compile(doc) == second.compile(doc), "two compilations of one document differ"


class _Reads(dict):
    """``os.environ`` as an importer sees it: the names it asks for are noted."""

    def __init__(self, data: dict[str, str]) -> None:
        super().__init__(data)
        self.asked: list[str] = []

    def __getitem__(self, key: str) -> str:
        self.asked.append(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        self.asked.append(key)
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self.asked.append(str(key))
        return super().__contains__(key)


@contextlib.contextmanager
def _watched() -> Iterator[tuple[_Reads, str]]:
    env, old = _Reads(dict(os.environ)), os.getcwd()
    with tempfile.TemporaryDirectory(prefix="mas-kit-importer-") as folder:
        os.chdir(folder)
        try:
            with mock.patch.object(os, "environ", env):
                yield env, folder
        finally:
            os.chdir(old)


@invariant("PI-10", "It reads no environment variable and writes no file: the document is all it reads.")
def _pure(s: PolicyImporterSubject) -> None:
    for ex in s.examples():
        with _watched() as (env, folder):
            s.tables(ex["document"])
            written = os.listdir(folder)
        assert not env.asked, f"it read the environment variable {env.asked[0]!r}"
        assert not written, f"it wrote {written[0]!r}"


def run_invariants(subject: PolicyImporterSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class PolicyImporterConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> PolicyImporterSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return PolicyImporterSubject(cls, self.plugin_name or cls.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
