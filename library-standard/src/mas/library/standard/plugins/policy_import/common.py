#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the importers share: refusing by name, and the question to a human that both a duty and a user task ask."""

from __future__ import annotations

import ast
import keyword
import operator
import re
from collections.abc import Iterable, Mapping
from typing import Any

from mas.runtime.contracts.policy_importer import Unsupported

#: Words for a comparison, as a customer reads it.
WORDS = {
    "==": "is",
    "!=": "is not",
    "<": "is less than",
    "<=": "is at most",
    ">": "is more than",
    ">=": "is at least",
    "in": "is one of",
    "not in": "is none of",
}
SCHEDULER_CALL = "dp_scheduler.call"
SCHEDULER_RESULT = "dp_scheduler.result"
SCHEDULER_RESOLVED = "dp_scheduler.resolved"


def slug(text: str) -> str:
    """``text`` as an identifier: lower case, letters, digits and underscores."""
    return re.sub(r"\W+", "_", text).strip("_").lower() or "x"


def only_keys(body: Mapping[str, Any], allowed: Iterable[str], where: str) -> None:
    """Refuse the first key of ``body`` that is not one of ``allowed``, by name."""
    for key in body:
        if key not in allowed:
            raise Unsupported(str(key), where)


def mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise Unsupported(type(value).__name__, where, "is not a mapping")
    return value


def items(value: Any, where: str) -> list[Any]:
    """``value`` as a list: a missing key is empty, one item is a list of one."""
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def name_of(value: Any, where: str, prefix: str = "odrl:") -> str:
    """A name written as text or as ``{"@id": text}``, without the ``prefix`` of the vocabulary it comes from."""
    if isinstance(value, Mapping) and set(value) == {"@id"}:
        value = value["@id"]
    if not isinstance(value, str) or not value.strip():
        raise Unsupported(str(value), where, "is not a name")
    return value.strip().removeprefix(prefix) if prefix else value.strip()


def argument(value: Any, where: str) -> str:
    """An argument of a call, as a condition names it: a plain identifier (a word of the language is not one)."""
    if not isinstance(value, str) or not value.isidentifier() or keyword.iskeyword(value):
        raise Unsupported(str(value), where, "is not the name of an argument of a call")
    return value


def scalar(value: Any, where: str) -> Any:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        raise Unsupported(str(value), where, "is not a number or a text")
    return value


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def question_inputs(
    table: str, asker: str, role: str = ""
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """The inputs, links and rules of the human's answer to the question a table asked (variables ``approval``:
    ``none``, ``asked``, ``given``, and ``held``: the digest of the call asked about; the table declares the parameter
    ``digest``). A yes counts only when it answers the held call the table asked about, and, when ``role`` is given,
    only from a human whose ``roles`` hold it; a yes from anyone else for that call is refused and the next call asks
    again; a yes for another call, or one nobody asked for, changes nothing."""
    who = f" and {role!r} in roles" if role else ""
    inputs = {
        "human_yes": {"when": f"answer == 'allow'{who}", "doc": f"{asker} said yes to the question the table asked"},
    }
    links = [{"from": SCHEDULER_RESOLVED, "to": f"{table}.human_yes", "role": "veto", "answers": ["allow"]}]
    mine = "approval == 'asked' and digest == held"
    rules = [
        {"input": "human_yes", "guard": mine, "set": {"approval": "'given'"}},
        {"input": "human_yes", "guard": f"not ({mine})"},
    ]
    if role:
        inputs["human_unqualified"] = {"when": "answer == 'allow'", "doc": f"a yes from someone who is not {asker}"}
        links.append(
            {
                "from": SCHEDULER_RESOLVED,
                "to": f"{table}.human_unqualified",
                "role": "veto",
                "answers": ["allow", "block"],
            }
        )
        rules += [
            {"input": "human_unqualified", "guard": mine, "set": {"approval": "'none'", "held": "0"}, "out": "'block'"},
            {"input": "human_unqualified", "guard": f"not ({mine})", "out": "''"},
        ]
    return inputs, links, rules


def question_properties(asker: str, role: str = "", *, can_ask: bool = True) -> dict[str, Any]:
    """The properties, in words, of the question's own inputs (``can_ask``: the question is asked from every state)."""
    props: dict[str, Any] = {
        "yes_is_taken": {
            "kind": "transition",
            "when": "input == 'human_yes' and approval == 'asked'",
            "expr": "next_approval == 'given' or next_approval == approval",
            "doc": f"{cap(asker)}'s yes is taken only when it answers the call that was asked about"
            + (f", and only from a human who holds the role {role}." if role else "."),
        },
        "yes_nobody_asked_for_changes_nothing": {
            "kind": "transition",
            "when": "input == 'human_yes' and approval != 'asked'",
            "expr": "next_approval == approval",
            "doc": "A yes to a question nobody asked changes nothing.",
        },
    }
    if role:
        props["unqualified_yes_is_refused"] = {
            "kind": "transition",
            "when": "input == 'human_unqualified' and approval == 'asked'",
            "expr": "next_approval != 'given'",
            "doc": f"A yes from a human who does not hold the role {role} never lets the call through.",
        }
    if can_ask:
        props["can_get_a_yes"] = {
            "kind": "reaches",
            "expr": "approval == 'given'",
            "doc": f"{cap(asker)} can always be asked and say yes: no rule leaves the question stuck.",
        }
    return props


def question_vars() -> dict[str, Any]:
    return {"approval": {"domain": ["none", "asked", "given"], "init": "none"}, "held": {"domain": "nat", "init": 0}}


def ask_rules(name: str, where: str = "True") -> list[dict[str, Any]]:
    """The rules of an input that needs a yes (in the states ``where`` holds): ask and remember which call was asked
    about, ask again for another call, and let through only that call, once (the yes is spent)."""
    here = f"({where}) and "
    ask = {"set": {"approval": "'asked'", "held": "digest"}, "out": "'hold'"}
    return [
        {"input": name, "guard": f"{here}approval == 'none'", **ask},
        {"input": name, "guard": f"{here}approval == 'asked' and digest == held", "out": "'hold'"},
        {"input": name, "guard": f"{here}approval == 'asked' and digest != held", **ask},
        {
            "input": name,
            "guard": f"{here}approval == 'given' and digest == held",
            "set": {"approval": "'none'", "held": "0"},
            "out": "'allow'",
        },
        {"input": name, "guard": f"{here}approval == 'given' and digest != held", **ask},
    ]


# ---- telling two conditions apart: what can be decided is decided, the rest is refused by the caller ---------

_FLIP = {"==": "!=", "!=": "==", "<": ">=", "<=": ">", ">": "<=", ">=": "<", "in": "not in", "not in": "in"}
_OPS = {
    ast.Eq: "==",
    ast.NotEq: "!=",
    ast.Lt: "<",
    ast.LtE: "<=",
    ast.Gt: ">",
    ast.GtE: ">=",
    ast.In: "in",
    ast.NotIn: "not in",
}
_TEST = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "in": lambda a, b: a in b,
    "not in": lambda a, b: a not in b,
}
Atom = tuple[str, str, Any]  # (argument, operator, constant or tuple of constants)


def atoms_of(expr: str) -> list[Atom] | None:
    """A condition as a conjunction of ``args.x <op> constant`` atoms, or ``None`` when it is anything else (an
    ``or``, a call, a comparison of two arguments): such a condition cannot be told apart from another."""
    try:
        return _atoms(ast.parse(expr.strip(), mode="eval").body, False)
    except SyntaxError:
        return None


def _atoms(node: ast.expr, negated: bool) -> list[Atom] | None:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _atoms(node.operand, not negated)
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And) and not negated:
        parts = [_atoms(v, False) for v in node.values]
        return None if any(p is None for p in parts) else [a for p in parts for a in p or []]
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _OPS:
        left, right, op = node.left, node.comparators[0], _OPS[type(node.ops[0])]
        if not (isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name) and left.value.id == "args"):
            return None
        if isinstance(right, ast.Constant):
            value: Any = right.value
        elif isinstance(right, ast.Tuple) and all(isinstance(e, ast.Constant) for e in right.elts):
            value = tuple(e.value for e in right.elts if isinstance(e, ast.Constant))
        else:
            return None
        return [(left.attr, _FLIP[op] if negated else op, value)]
    return None


def _candidates(atoms: list[Atom]) -> list[Any]:
    """Values of one argument that stand for every region the atoms can tell apart (and for a missing argument)."""
    consts = [c for _, _, v in atoms for c in (v if isinstance(v, tuple) else (v,))]
    numbers = sorted({c for c in consts if isinstance(c, int | float) and not isinstance(c, bool)})
    extra = [(a + b) / 2 for a, b in zip(numbers, numbers[1:], strict=False)]
    if numbers:
        extra += [numbers[0] - 1, numbers[-1] + 1]
    return [*consts, *extra, "\x00other", None]


def disjoint(first: list[Atom], second: list[Atom]) -> bool:
    """True when no call can meet both conjunctions: for one argument no value meets every atom on it. A comparison of
    values that cannot be compared (a text with a number) is false, as it is when a table reads the call."""
    both = [*first, *second]
    for arg in {a for a, _, _ in both}:
        mine = [(op, v) for a, op, v in both if a == arg]
        for value in _candidates([(arg, op, v) for op, v in mine]):
            try:
                if all(_TEST[op](value, v) for op, v in mine):
                    break
            except TypeError:
                continue
        else:
            return True
    return False
