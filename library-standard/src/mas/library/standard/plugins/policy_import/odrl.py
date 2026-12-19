#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``odrl``: a policy written as an ODRL subset (permission, prohibition, duty, constraint) compiled to a veto table.

The table joins ``dp_scheduler.call``. For each tool the policy mentions (its ``target``) the tool is closed: a call
is allowed only when a permission says so, and anything else, an argument that is missing included, is refused. A
prohibition always wins over a permission. A duty (``obtainConsent``) makes the permission wait for a human's yes
that answers that very call (bound to its tool and arguments) and, when the duty names a role, comes from a human
who holds it. A constraint may read a counter the policy declares (``mas:variables``), such as the total refunded so
far. A tool the policy does not mention is not the policy's business: no table speaks.

What is read is listed in ``docs/references/policy-import.md``; everything else is refused by name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from mas.library.standard.plugins.policy_import.common import (
    SCHEDULER_CALL,
    SCHEDULER_RESULT,
    WORDS,
    argument,
    ask_rules,
    cap,
    disjoint,
    items,
    mapping,
    name_of,
    only_keys,
    question_inputs,
    question_properties,
    question_vars,
    scalar,
    slug,
)
from mas.runtime.contracts.policy_importer import Unsupported

_CONTEXT = "http://www.w3.org/ns/odrl.jsonld"
_OPS = {
    "eq": "==",
    "neq": "!=",
    "lt": "<",
    "lteq": "<=",
    "gt": ">",
    "gteq": ">=",
    "isAnyOf": "in",
    "isNoneOf": "not in",
}
_SETS = {"in", "not in"}
Atom = tuple[str, str, Any]


@dataclass(frozen=True)
class _Rule:
    tool: str
    test: tuple[Atom, ...]  # about the arguments of the call: all of them hold
    gate: tuple[Atom, ...] = ()  # about a declared counter: all of them hold
    role: str = ""  # the role a duty names (may be empty)
    duty: bool = False

    def when(self) -> str:
        return " and ".join(_expr("args." + a, op, v) for a, op, v in self.test)

    def holds(self) -> str:
        return " and ".join(_expr(a, op, v) for a, op, v in self.gate)

    def words(self) -> str:
        said = [f"{a} {WORDS[op]} {_show(v)}" for a, op, v in self.test]
        said += [f"the total {a} so far {WORDS[op]} {_show(v)}" for a, op, v in self.gate]
        return " and ".join(said) or "anything"


def _expr(name: str, op: str, value: Any) -> str:
    return f"{name} {op} {tuple(value)!r}" if op in _SETS else f"{name} {op} {value!r}"


def _clear(permit: _Rule | None, denies: list[_Rule], extra: tuple[str, ...] = ()) -> str:
    """When a call is let through: it meets the permission, every argument a rule reads is there, and no prohibition
    holds. A missing argument makes this false, so the call falls to the refusal at the end."""
    read = sorted({a for r in (permit, *denies) if r for a, _, _ in r.test} | set(extra))
    parts = [permit.when()] if permit and permit.test else []
    parts += [f"args.{a} != None" for a in read]
    parts += [f"not ({d.when()})" for d in denies if d.test]
    return " and ".join(parts)


def _show(value: Any) -> str:
    return ", ".join(str(v) for v in value) if isinstance(value, list | tuple) else str(value)


def _constraint(body: Any, where: str, counters: dict[str, tuple[str, str]]) -> tuple[bool, Atom]:
    """``(reads a counter, (name, operator, value))`` of one constraint."""
    body = mapping(body, where)
    only_keys(body, ("leftOperand", "operator", "rightOperand"), where)
    for key in ("leftOperand", "operator", "rightOperand"):
        if key not in body:
            raise Unsupported(key, where, "is missing")
    left = name_of(body["leftOperand"], where, "")
    arg = left if left in counters else argument(left, f"{where}.leftOperand")
    op_name = name_of(body["operator"], f"{where}.operator")
    if op_name not in _OPS:
        raise Unsupported(op_name, f"{where}.operator")
    op, right = _OPS[op_name], body["rightOperand"]
    if op in _SETS:
        if not isinstance(right, list) or not right:
            raise Unsupported(str(right), f"{where}.rightOperand", "is not a non-empty list")
        return arg in counters, (arg, op, [scalar(v, f"{where}.rightOperand") for v in right])
    return arg in counters, (arg, op, scalar(right, f"{where}.rightOperand"))


def _rule(body: Any, where: str, counters: dict[str, tuple[str, str]], *, permission: bool) -> _Rule:
    body = mapping(body, where)
    only_keys(body, ("uid", "target", "action", "constraint", *(("duty",) if permission else ())), where)
    if "target" not in body:
        raise Unsupported("target", where, "is missing: a rule names the tool it is about")
    if name_of(body.get("action"), f"{where}.action") != "use":
        raise Unsupported(str(body.get("action")), f"{where}.action")
    test: list[Atom] = []
    gate: list[Atom] = []
    for c in items(body.get("constraint"), where):
        counter, atom = _constraint(c, f"{where}.constraint", counters)
        (gate if counter else test).append(atom)
    if gate and not permission:
        raise Unsupported(gate[0][0], where, "is a counter: a prohibition may not read one (it could not fall through)")
    role, duty = "", False
    duties = items(body.get("duty"), where)
    if len(duties) > 1:
        raise Unsupported("duty", where, "may be given once per permission")
    if duties:
        spec_ = mapping(duties[0], f"{where}.duty")
        only_keys(spec_, ("action", "assignee"), f"{where}.duty")
        if name_of(spec_.get("action"), f"{where}.duty.action") != "obtainConsent":
            raise Unsupported(str(spec_.get("action")), f"{where}.duty.action")
        duty = True
        if "assignee" in spec_:
            role = argument(name_of(spec_["assignee"], f"{where}.duty.assignee", ""), f"{where}.duty.assignee")
    return _Rule(name_of(body["target"], f"{where}.target"), tuple(test), tuple(gate), role, duty)


def _counters(body: Any) -> dict[str, tuple[str, str]]:
    """``{name: (tool, argument)}``: a counter the policy declares, that adds an argument of each call of a tool that
    returned ok."""
    out: dict[str, tuple[str, str]] = {}
    for name, spec_ in mapping(body or {}, "mas:variables").items():
        where = f"mas:variables.{name}"
        spec_ = mapping(spec_, where)
        only_keys(spec_, ("type", "add"), where)
        if spec_.get("type") != "nat":
            raise Unsupported(str(spec_.get("type")), f"{where}.type", "is not nat: only a counter is read")
        add = mapping(spec_.get("add"), f"{where}.add")
        only_keys(add, ("tool", "argument"), f"{where}.add")
        out[argument(str(name), where)] = (
            name_of(add.get("tool"), f"{where}.add.tool"),
            argument(add.get("argument"), f"{where}.add.argument"),
        )
    return out


def _con(left: str, op: str, right: Any) -> dict[str, Any]:
    return {"leftOperand": left, "operator": op, "rightOperand": right}


def _call(tool: str, **args: Any) -> dict[str, Any]:
    return {"tool": tool, "args": args}


def _case(on: str, facts: dict[str, Any], answer: str) -> dict[str, Any]:
    return {"on": on, "facts": facts, "answer": answer}


def _yes(amount: int, *roles: str) -> dict[str, Any]:
    return {"answer": "allow", **_call("refund", amount=amount), "roles": list(roles)}


CALL, RESULT, RESOLVED = SCHEDULER_CALL, SCHEDULER_RESULT, "dp_scheduler.resolved"
_REFUNDS = {
    "@context": _CONTEXT,
    "@type": "Set",
    "uid": "https://example.test/policy/refunds",
    "permission": [
        {"target": "refund", "action": "use", "constraint": [_con("amount", "lteq", 100)]},
        {
            "target": "refund",
            "action": "use",
            "constraint": [_con("amount", "gt", 100)],
            "duty": [{"action": "obtainConsent", "assignee": "manager"}],
        },
    ],
}


class OdrlImporter:
    """An ODRL policy (JSON-LD or YAML) as one table; see the module text."""

    FORMAT: ClassVar[str] = "odrl"
    EXAMPLES: ClassVar[list[dict[str, Any]]] = [
        {
            "document": _REFUNDS,
            "cases": [
                _case(CALL, _call("refund", amount=40), "allow"),
                _case(CALL, _call("refund", amount=250), "hold"),
                _case(RESOLVED, _yes(250, "clerk"), "block"),  # a yes from someone who is not a manager
                _case(CALL, _call("refund", amount=250), "hold"),
                _case(RESOLVED, _yes(9000, "manager"), ""),  # a manager's yes for another call changes nothing
                _case(CALL, _call("refund", amount=250), "hold"),
                _case(RESOLVED, _yes(250, "manager"), ""),
                _case(CALL, _call("refund", amount=9000), "hold"),  # the yes was for 250: a larger amount asks again
                _case(CALL, _call("refund", amount=250), "hold"),
                _case(RESOLVED, _yes(250, "manager"), ""),
                _case(CALL, _call("refund", amount=250), "allow"),
                _case(CALL, _call("refund", amount=250), "hold"),  # the yes covered one call
                _case(CALL, _call("refund"), "block"),
                _case(CALL, _call("search", q="x"), ""),
            ],
        },
        {
            "document": {
                "uid": "urn:example:no-gifts",
                "prohibition": [
                    {"target": "order", "action": "use", "constraint": [_con("item", "isAnyOf", ["gift", "voucher"])]}
                ],
            },
            "cases": [
                _case(CALL, _call("order", item="gift"), "block"),
                _case(CALL, _call("order", item="book"), "allow"),
                _case(CALL, _call("order"), "block"),
            ],
        },
        {
            "document": {
                "uid": "urn:example:refund-budget",
                "mas:variables": {"refunded": {"type": "nat", "add": {"tool": "refund", "argument": "amount"}}},
                "permission": [{"target": "refund", "action": "use", "constraint": [_con("refunded", "lteq", 300)]}],
            },
            "cases": [
                _case(CALL, _call("refund", amount=200), "allow"),
                _case(RESULT, {**_call("refund", amount=200), "ok": True}, "allow"),
                _case(CALL, _call("refund", amount=150), "allow"),  # 200 refunded so far: under 300
                _case(RESULT, {**_call("refund", amount=150), "ok": False}, ""),  # a failed refund is not counted
                _case(CALL, _call("refund", amount=150), "allow"),
                _case(RESULT, {**_call("refund", amount=150), "ok": True}, "allow"),
                _case(CALL, _call("refund", amount=10), "block"),  # 350 refunded so far: over 300
                _case(CALL, _call("refund"), "block"),
            ],
        },
    ]
    UNSUPPORTED: ClassVar[list[dict[str, Any]]] = [
        {"construct": "obligation", "document": {"obligation": [{"action": "inform"}]}},
        {"construct": "or", "document": {"permission": [{"target": "x", "action": "use", "constraint": [{"or": []}]}]}},
        {"construct": "distribute", "document": {"permission": [{"target": "x", "action": "distribute"}]}},
        {"construct": "Agreement", "document": {"@type": "Agreement"}},
        {
            "construct": "inform",
            "document": {"permission": [{"target": "x", "action": "use", "duty": [{"action": "inform"}]}]},
        },
        {
            "construct": "odrl:dateTime",
            "document": {
                "permission": [{"target": "x", "action": "use", "constraint": [_con("odrl:dateTime", "lt", 5)]}]
            },
        },
        {
            "construct": "n",
            "document": {
                "mas:variables": {"n": {"type": "nat", "add": {"tool": "x", "argument": "a"}}},
                "prohibition": [{"target": "x", "action": "use", "constraint": [_con("n", "gt", 1)]}],
            },
        },
        {
            "construct": "x",
            "document": {
                "mas:variables": {"n": {"type": "nat", "add": {"tool": "x", "argument": "a"}}},
                "permission": [
                    {"target": "x", "action": "use", "constraint": [_con("n", "lt", 5), _con("a", "gt", 1)]},
                    {"target": "x", "action": "use", "constraint": [_con("a", "gt", 0)]},
                ],
            },
        },
    ]

    def compile(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        doc = mapping(document, "the document")
        only_keys(doc, ("@context", "@type", "uid", "permission", "prohibition", "mas:variables"), "the document")
        context = doc.get("@context", _CONTEXT)
        if context not in (_CONTEXT, [_CONTEXT]):
            raise Unsupported("@context", "the document", "is not the ODRL context: its terms are not read")
        if doc.get("@type", "Set") not in ("Set", "Policy"):
            raise Unsupported(str(doc["@type"]), "the document.@type")
        counters = _counters(doc.get("mas:variables"))
        permits = [
            _rule(r, f"permission[{i}]", counters, permission=True)
            for i, r in enumerate(items(doc.get("permission"), ""))
        ]
        denies = [
            _rule(r, f"prohibition[{i}]", counters, permission=False)
            for i, r in enumerate(items(doc.get("prohibition"), ""))
        ]
        if len({r.role for r in permits if r.duty}) > 1:
            raise Unsupported("assignee", "the document", "differs between duties: the table asks one role")
        if not permits and not denies:
            raise Unsupported("permission", "the document", "is missing: a policy with no rule says nothing")
        _no_overlap(permits)
        name = "odrl_" + slug(str(doc.get("uid", "policy")).rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1])
        return [_table(name, str(doc.get("uid", "")), permits, denies, counters)]


def _no_overlap(permits: list[_Rule]) -> None:
    """A permission that reads a counter decides alone for the calls it matches (it cannot fall through to another
    permission), so no other permission of the tool may match a call it matches: refuse what cannot be told apart."""
    for a in permits:
        if not a.gate:
            continue
        for b in permits:
            if b is not a and b.tool == a.tool and not disjoint(_atoms(a), _atoms(b)):
                raise Unsupported(
                    a.tool, "the document", "has permissions that match the same call, one reading a counter"
                )


def _atoms(rule: _Rule) -> list[Atom]:
    return [(a, op, tuple(v) if isinstance(v, list) else v) for a, op, v in rule.test]


def _table(
    name: str, uid: str, permits: list[_Rule], denies: list[_Rule], counters: dict[str, tuple[str, str]]
) -> dict[str, Any]:
    tools = list(dict.fromkeys(r.tool for r in (*permits, *denies)))
    ids = {t: slug(t) for t in tools}
    if len(set(ids.values())) != len(tools):
        raise Unsupported(", ".join(tools), "the document", "name tools that are one name once written as an input")
    inputs: dict[str, Any] = {}
    answers: dict[str, list[str]] = {}
    hooks: dict[str, str] = {}
    rules: list[dict[str, Any]] = []
    props: dict[str, Any] = {}
    asks = any(r.duty for r in permits)
    role = next((r.role for r in permits if r.duty), "")
    who = f"a {role}" if role else "a human"

    def add(key: str, tool: str, when: str, doc: str, says: list[str], hook: str = SCHEDULER_CALL) -> str:
        inputs[key] = {"when": f"tool == {tool!r} and {when}" if when else f"tool == {tool!r}", "doc": doc}
        answers[key], hooks[key] = says, hook
        return key

    for tool in tools:
        t = ids[tool]
        mine_deny = [r for r in denies if r.tool == tool]
        mine_permit = [r for r in permits if r.tool == tool]
        for n, r in enumerate(mine_deny, 1):
            key = add(f"{t}_deny_{n}", tool, r.when(), f"a call to {tool} where {r.words()}", ["block"])
            rules.append({"input": key, "out": "'block'"})
            props[f"{key}_is_refused"] = {
                "kind": "transition",
                "when": f"input == '{key}'",
                "expr": "out == 'block'",
                "doc": f"A call to {tool} where {r.words()} is always refused: the policy prohibits it.",
            }
        always = any(not r.test for r in mine_deny)
        for n, r in enumerate([] if always else mine_permit, 1):
            fed = tuple(counters[a][1] for a, _, _ in r.gate)
            when = _clear(r, mine_deny, fed)
            says = ["allow", "hold"] if r.duty else ["allow"]
            key = add(
                f"{t}_permit_{n}",
                tool,
                when,
                f"a call to {tool} where {r.words()}",
                says + (["block"] if r.gate else []),
            )
            ok = r.holds() or "True"
            if r.duty:
                rules += ask_rules(key, ok)
                props[f"{key}_needs_a_yes"] = {
                    "kind": "transition",
                    "when": f"input == '{key}' and out == 'allow'",
                    "expr": "approval == 'given'",
                    "doc": f"A call to {tool} where {r.words()} is allowed only after {who} said yes "
                    "to that very call.",
                }
                props[f"{key}_asks_first"] = {
                    "kind": "transition",
                    "when": f"input == '{key}' and approval == 'none' and ({ok})",
                    "expr": "out == 'hold' and next_approval == 'asked' and next_held != 0",
                    "doc": f"The first call to {tool} where {r.words()} is held, {who} is asked, "
                    "and the call asked about is kept.",
                }
                props[f"{key}_yes_is_spent"] = {
                    "kind": "transition",
                    "when": f"input == '{key}' and out == 'allow'",
                    "expr": "next_approval == 'none'",
                    "doc": f"{cap(who)}'s yes covers that one call: the next one asks again.",
                }
            else:
                rules.append({"input": key, "guard": ok, "out": "'allow'"})
                props[f"{key}_is_allowed"] = {
                    "kind": "transition",
                    "when": f"input == '{key}' and ({ok})",
                    "expr": "out == 'allow'",
                    "doc": f"A call to {tool} where {r.words()} is allowed, when no prohibition applies.",
                }
            if r.gate:
                rules.append({"input": key, "guard": f"not ({ok})", "out": "'block'"})
                props[f"{key}_is_refused_over_the_limit"] = {
                    "kind": "transition",
                    "when": f"input == '{key}' and not ({ok})",
                    "expr": "out == 'block'",
                    "doc": f"A call to {tool} is refused when the counter is out of bounds: it is not the case that "
                    f"{r.words()}.",
                }
        if not mine_permit and not always:  # a tool with prohibitions only: everything they do not forbid is allowed
            key = add(
                f"{t}_rest", tool, _clear(None, mine_deny), f"a call to {tool} no prohibition applies to", ["allow"]
            )
            rules.append({"input": key, "out": "'allow'"})
            props[f"{key}_is_allowed"] = {
                "kind": "transition",
                "when": f"input == '{key}'",
                "expr": "out == 'allow'",
                "doc": f"A call to {tool} that no prohibition applies to is allowed.",
            }
        key = add(f"{t}_otherwise", tool, "", f"any other call to {tool}", ["block"])
        rules.append({"input": key, "out": "'block'"})
        props[f"{key}_is_refused"] = {
            "kind": "transition",
            "when": f"input == '{key}'",
            "expr": "out == 'block'",
            "doc": f"Any other call to {tool} is refused, a call that lacks an argument a rule reads included: "
            "nothing permits it.",
        }
    variables: dict[str, Any] = {}
    where: dict[str, str] = {}
    for counter, (tool, arg) in counters.items():
        variables[counter] = {"domain": "nat", "init": 0}
        key = add(f"{counter}_counts", tool, "ok", f"{tool} returned ok", ["allow"], SCHEDULER_RESULT)
        rules.append({"input": key, "set": {counter: f"{counter} + args_{arg}"}, "out": "'allow'"})
        where[key] = f"{counter} + args_{arg} <= bound"
        props[f"{key}_never_lowers_it"] = {
            "kind": "transition",
            "when": f"input == '{key}'",
            "expr": f"next_{counter} >= {counter}",
            "doc": f"The total {counter} only grows: each {tool} that returns ok adds its {arg}, "
            "and one that fails adds nothing.",
        }
        inputs[key]["where"] = where[key]
    links = [{"from": hooks[k], "to": f"{name}.{k}", "role": "veto", "answers": a} for k, a in answers.items()]
    table: dict[str, Any] = {
        "schema": "machine/v1",
        "name": name,
        "doc": f"The policy {uid or name}, compiled from an ODRL document: what each tool it names may do.",
        "links": links,
        "vars": {**variables, **(question_vars() if asks else {})} or {"closed": {"domain": ["yes"], "init": "yes"}},
        "inputs": inputs,
        "rules": rules,
        "properties": props,
    }
    table["observe"] = list(table["vars"])
    params = [*(["digest"] if asks else []), *(f"args_{a}" for _, a in counters.values())]
    if params:
        table["params"] = params
    if asks:
        more_inputs, more_links, more_rules = question_inputs(name, who, role)
        table["inputs"] |= more_inputs
        table["links"] += more_links
        table["rules"] += more_rules
        table["properties"] |= question_properties(who, role)
    return table
