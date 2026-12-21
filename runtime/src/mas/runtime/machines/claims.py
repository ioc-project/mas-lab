#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a table promises, checked when it loads: a table that breaks a claim is refused.

A claim is written beside the rows it is about (``claims`` of ``kernel.yaml``) and is one of three kinds.

* A **row claim** names an event and the facts it holds for (``when``, a value or a list of values; a fact left out is
  any value). In every state of those facts, the row that fires must do the steps ``has`` in that order (other steps
  may lie between them) and none of ``lacks``; the same for the words it sends (``says`` and ``silent``).
* A **fact claim** names a fact the code computes (``computed``: a function the table names) and lists cases
  (``given`` the arguments, ``is`` the value): the function must give each one. This is how a fact that is not a
  plain input of the table, such as "this tool is blacklisted", is stated.

* A **step claim** names a step the table writes itself (``step``) and lists what it may write (``writes``): the
  state fields, peer events and store operations its actions name. It is checked by ``mas.runtime.kernel.actions``.

The check has no state of its own: it reads the compiled table it is given, so a test can hand it an edited one.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator, Mapping
from itertools import product
from typing import Any


def _word(value: Any) -> str:
    return ("yes" if value else "no") if isinstance(value, bool) else str(value)


def _in_order(wanted: list[str], steps: tuple[str, ...]) -> bool:
    rest = iter(steps)
    return all(name in rest for name in wanted)


def _states(reads: tuple[str, ...], domains: Mapping[str, frozenset[str]], when: Mapping[str, Any]) -> Iterator[tuple]:
    pools = []
    for fact in reads:
        want = when.get(fact)
        wanted = want if isinstance(want, list) else [want]
        pools.append(sorted(domains[fact]) if want is None else [_word(v) for v in wanted])
    return product(*pools)


def _row_problems(name: str, claim: Mapping[str, Any], table: Mapping, reads: Mapping, domains: Mapping) -> list[str]:
    event = claim["event"]
    if event not in table:
        return [f"claim {name}: the table has no event {event}"]
    when = claim.get("when") or {}
    if not set(when) <= set(reads[event]):
        return [f"claim {name}: event {event} does not read {sorted(set(when) - set(reads[event]))}"]
    out = []
    for facts in _states(reads[event], domains, when):
        move = next(m for guards, m in table[event] if all(facts[i] in values for i, values in guards))
        shown = f"{event} {dict(zip(reads[event], facts, strict=True))} fires {move.row}"
        has, lacks = list(claim.get("has") or ()), set(claim.get("lacks") or ())
        says, silent = set(claim.get("says") or ()), set(claim.get("silent") or ())
        if not _in_order(has, move.do):
            out.append(f"claim {name}: {shown}, which does not do {has} in this order ({list(move.do)})")
        if lacks & set(move.do):
            out.append(f"claim {name}: {shown}, which does {sorted(lacks & set(move.do))}")
        if not says <= set(move.out) or silent & set(move.out):
            out.append(f"claim {name}: {shown}, which says {list(move.out)}, not as the claim wants")
    return out


def _fact_problems(name: str, claim: Mapping[str, Any], computed: Mapping[str, Callable]) -> list[str]:
    fn = computed.get(claim["fact"])
    if fn is None:
        return [f"claim {name}: the table computes no fact {claim['fact']}"]
    out = []
    for case in claim["cases"]:
        given = {k: v for k, v in case.items() if k != "is"}
        got = fn(**given)
        if got != case["is"]:
            out.append(f"claim {name}: {claim['fact']}({given}) is {got!r}, the claim says {case['is']!r}")
    return out


def functions(computed: Mapping[str, Any]) -> dict[str, Callable]:
    """The functions ``computed`` names (``module:function``), by fact."""
    out = {}
    for fact, body in computed.items():
        module, _, attr = str(body["by"]).partition(":")
        out[fact] = getattr(importlib.import_module(module), attr)
    return out


def problems(data: Mapping[str, Any], table: Mapping, reads: Mapping, domains: Mapping) -> list[str]:
    """Every claim of ``data`` (a table file) that the compiled ``table`` or the computed facts do not keep."""
    computed = functions(data.get("computed") or {})
    out: list[str] = []
    for name, claim in (data.get("claims") or {}).items():
        if "fact" in claim:
            out += _fact_problems(name, claim, computed)
        elif "step" not in claim:  # a claim about what a step writes is read by ``kernel.actions``
            out += _row_problems(name, claim, table, reads, domains)
    return out
