#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The contract of a policy importer, and the one fact of an offer a table reads its numbers from."""

from __future__ import annotations

from typing import Any, ClassVar

from mas.runtime.contracts.policy_importer import PolicyImporter, Unsupported
from mas.runtime.machines import policy, spec

CALL = "dp_scheduler.call"


class Tiny:
    FORMAT: ClassVar[str] = "tiny"
    EXAMPLES: ClassVar[list] = []
    UNSUPPORTED: ClassVar[list] = []

    def compile(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        return []


def test_an_unsupported_construct_is_named_in_its_error() -> None:
    err = Unsupported("obligation", "the document")
    assert isinstance(err, ValueError) and err.construct == "obligation"
    assert "'obligation'" in str(err) and "not understood" in str(err)


def test_a_class_with_the_three_declarations_and_compile_is_a_policy_importer() -> None:
    assert isinstance(Tiny(), PolicyImporter)
    assert not isinstance(object(), PolicyImporter)


def _table() -> spec.Machine:
    """Lets a call through once, and only the one it was first asked for: ``held`` is the number the host gave."""
    return spec.from_dict(
        {
            "schema": "machine/v1",
            "name": "digest",
            "params": ["digest"],
            "links": [{"from": CALL, "to": "digest.c", "role": "veto", "answers": ["allow", "block"]}],
            "vars": {"held": {"domain": "nat", "init": 0}},
            "observe": ["held"],
            "inputs": {"c": {"when": "tool == 't'"}},
            "rules": [
                {"input": "c", "guard": "held == 0", "set": {"held": "digest"}, "out": "'allow'"},
                {"input": "c", "guard": "held == digest", "out": "'allow'"},
                {"input": "c", "guard": "held != 0 and held != digest", "out": "'block'"},
            ],
        }
    )


def test_a_table_reads_its_params_from_the_fact_params_the_host_gives() -> None:
    rules = policy.PolicySet([_table()])
    one, two = {"tool": "t", "params": {"digest": 7}}, {"tool": "t", "params": {"digest": 8}}
    assert rules.offer(CALL, one) == "allow"
    assert rules.offer(CALL, one) == "allow"
    assert rules.offer(CALL, two) == "block"
    assert rules.offer(CALL, {"tool": "u", "params": {"digest": 8}}) == ""


def test_a_host_that_gives_no_params_leaves_the_defaults() -> None:
    table = _table()
    assert policy._params(table, {"tool": "t"}) is None
    assert policy._params(table, {"tool": "t", "params": "not a mapping"}) is None
    assert policy._params(table, {"tool": "t", "params": {"other": 1}}) == table.params_for()
