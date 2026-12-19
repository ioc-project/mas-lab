#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The policy_importer kit is mutation-tested: each broken importer turns its named invariant red; real ones pass."""

from __future__ import annotations

import copy
import os
from typing import Any

import pytest
from mas.library.standard.plugins.policy_import.bpmn import BpmnImporter
from mas.library.standard.plugins.policy_import.odrl import OdrlImporter
from mas.testkit.contracts.policy_importer import (
    INVARIANTS,
    PolicyImporterConformance,
    PolicyImporterSubject,
    run_invariants,
)

DOC = {"refuse": "x"}
CASES = [
    {"on": "dp_scheduler.call", "facts": {"tool": "x", "args": {}}, "answer": "block"},
    {"on": "dp_scheduler.call", "facts": {"tool": "y", "args": {}}, "answer": ""},
]
TABLE: dict[str, Any] = {
    "schema": "machine/v1",
    "name": "tiny",
    "doc": "x is refused",
    "links": [{"from": "dp_scheduler.call", "to": "tiny.x_refused", "role": "veto", "answers": ["block"]}],
    "vars": {"closed": {"domain": ["yes"], "init": "yes"}},
    "observe": ["closed"],
    "inputs": {"x_refused": {"when": "tool == 'x'"}},
    "rules": [{"input": "x_refused", "out": "'block'"}],
    "properties": {
        "x_is_refused": {
            "kind": "transition",
            "when": "input == 'x_refused'",
            "expr": "out == 'block'",
            "doc": "A call to x is always refused by this policy.",
        }
    },
}


class Good:
    FORMAT = "tiny"
    EXAMPLES = [{"document": DOC, "cases": CASES}]
    UNSUPPORTED = [{"document": {"refuse": "x", "magic": 1}, "construct": "magic"}]

    def table(self) -> dict[str, Any]:
        return copy.deepcopy(TABLE)

    def compile(self, document):
        for key in document:
            if key != "refuse":
                raise ValueError(f"{key!r} is not understood")
        if not document:
            raise ValueError("an empty document")
        return [self.table()]


class NoFormat(Good):
    FORMAT = ""


class NoExamples(Good):
    EXAMPLES: list = []


class NoCases(Good):
    EXAMPLES = [{"document": DOC, "cases": []}]


class NoUnsupported(Good):
    UNSUPPORTED: list = []


class NotATable(Good):
    def compile(self, document):
        return ["x is refused"]


class NoTables(Good):
    def compile(self, document):
        return [] if document else super().compile(document)


class NotTotal(Good):
    def table(self):
        t = super().table()
        t["inputs"]["other"] = {"when": "tool == 'z'"}
        t["links"].append({"from": "dp_scheduler.call", "to": "tiny.other", "role": "veto", "answers": ["block"]})
        return t


class NoProperty(Good):
    def table(self):
        return {**super().table(), "properties": {}}


class NoSentence(Good):
    def table(self):
        t = super().table()
        t["properties"]["x_is_refused"]["doc"] = "refused"
        return t


class BreaksItsProperty(Good):
    def table(self):
        t = super().table()
        t["rules"] = [{"input": "x_refused", "out": "'allow'"}]
        t["links"][0]["answers"] = ["allow"]
        return t


class UnstatedInput(Good):
    def table(self):
        t = super().table()
        t["inputs"]["y_refused"] = {"when": "tool == 'y'"}
        t["rules"].append({"input": "y_refused", "out": "'block'"})
        t["links"].append({"from": "dp_scheduler.call", "to": "tiny.y_refused", "role": "veto", "answers": ["block"]})
        return t


class NoVeto(Good):
    def table(self):
        t = super().table()
        t["links"] = []
        return t


class WrongHook(Good):
    def table(self):
        t = super().table()
        t["links"][0]["from"] = "dp_scheduler.answer"
        return t


class WrongCase(Good):
    EXAMPLES = [{"document": DOC, "cases": [{**CASES[0], "answer": "allow"}]}]


class IgnoresUnknown(Good):
    def compile(self, document):
        return super().compile({k: v for k, v in document.items() if k == "refuse"} or document)


class DoesNotNameIt(Good):
    def compile(self, document):
        try:
            return super().compile(document)
        except ValueError:
            raise ValueError("the document is not valid") from None


class AcceptsEmpty(Good):
    def compile(self, document):
        return [self.table()] if not document else super().compile(document)


class Moving(Good):
    count = 0

    def table(self):
        type(self).count += 1
        t = super().table()
        t["doc"] = f"call number {type(self).count}"
        return t


class EditsDocument(Good):
    def compile(self, document):
        out = super().compile(document)
        document["seen"] = True
        return out


class ReadsEnv(Good):
    def table(self):
        t = super().table()
        t["doc"] = os.environ.get("MUTANT", "x is refused")
        return t


class WritesFile(Good):
    def table(self):
        with open("compiled.yaml", "w", encoding="utf-8") as handle:
            handle.write("x")
        return super().table()


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(PolicyImporterSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (NoFormat, "PI-01"),
    (NoExamples, "PI-01"),
    (NoCases, "PI-01"),
    (NoUnsupported, "PI-01"),
    (NotATable, "PI-02"),
    (NoTables, "PI-02"),
    (NotTotal, "PI-02"),
    (NoProperty, "PI-03"),
    (NoSentence, "PI-03"),
    (BreaksItsProperty, "PI-03"),
    (UnstatedInput, "PI-04"),
    (NoVeto, "PI-05"),
    (WrongHook, "PI-05"),
    (WrongCase, "PI-06"),
    (IgnoresUnknown, "PI-07"),
    (DoesNotNameIt, "PI-07"),
    (IgnoresUnknown, "PI-08"),
    (AcceptsEmpty, "PI-08"),
    (Moving, "PI-09"),
    (EditsDocument, "PI-09"),
    (ReadsEnv, "PI-10"),
    (WritesFile, "PI-10"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) == "fail"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestOdrlConformance(PolicyImporterConformance):
    plugin_class = OdrlImporter


class TestBpmnConformance(PolicyImporterConformance):
    plugin_class = BpmnImporter
