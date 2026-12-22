#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``bpmn``: a workflow written with BPMN's element names (sequence flow, exclusive gateway, user task) as one table.

The workflow is a map of steps. A service task is a tool call (``implementation`` names the tool), a user task is a
human's yes, an exclusive gateway chooses by a condition on the arguments of the next call. The table keeps where the
process is (``at``: the start, or after a task returned) and joins ``dp_scheduler.call`` and ``dp_scheduler.result``:
a call of a tool the process names is allowed only at a step that expects it, waits for a yes when a user task lies on
the way, and moves the process on only when its result comes back ok. A tool the process does not name is not its
business: no table speaks.

Exclusive gateways follow BPMN: the flows are tried in document order and the first condition that holds is taken (the
flow named by ``default``, if any, when none does), so the ways out of a gateway exclude each other by construction.
A process may name the argument that tells its cases apart (``case``): each value of it is its own instance.

The input is a YAML or JSON mapping with BPMN's element names, or a BPMN 2.0 XML file read with a parser that refuses
any DOCTYPE (so no entity, internal or external, is ever expanded).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any, ClassVar

from mas.library.standard.plugins.policy_import.bpmn_xml import MODEL, from_xml
from mas.library.standard.plugins.policy_import.common import (
    SCHEDULER_CALL,
    SCHEDULER_RESULT,
    Atom,
    argument,
    ask_rules,
    atoms_of,
    disjoint,
    items,
    mapping,
    only_keys,
    question_inputs,
    question_properties,
    question_vars,
    slug,
)
from mas.runtime.contracts.policy_importer import Unsupported
from mas.runtime.machines.policy import compile_when

_ATTRS = {"serviceTask": ("implementation",), "userTask": ("role",), "exclusiveGateway": ("default",)}
_KINDS = ("startEvent", "endEvent", "serviceTask", "userTask", "exclusiveGateway")


@dataclass(frozen=True)
class _Node:
    id: str
    kind: str
    name: str
    tool: str = ""
    role: str = ""  # a user task: the role whose yes is asked for
    default: str = ""  # a gateway: the id of the flow taken when no condition holds


@dataclass(frozen=True)
class _Path:
    """One way from a resting step to the next call: the conditions on the way, the user task on it, the task reached
    (``""`` when the way ends in an end event)."""

    conds: tuple[str, ...]
    user: str
    target: str


def _condition(text: Any, where: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise Unsupported(str(text), where, "is not a condition")
    try:
        compile_when(text)
        names = {n.id for n in ast.walk(ast.parse(text.strip(), mode="eval")) if isinstance(n, ast.Name)}
    except (ValueError, SyntaxError) as exc:
        raise Unsupported(text, where, f"is not a condition this importer reads ({exc})") from None
    if names - {"args"}:
        raise Unsupported(text, where, f"reads {sorted(names - {'args'})}: only the arguments of the call (args.x)")
    return text.strip()


class _Process:
    def __init__(self, body: dict[str, Any]) -> None:
        only_keys(body, ("id", "name", "case", "sequenceFlow", *_KINDS), "process")
        self.id = slug(str(body.get("id", "workflow")))
        self.case = argument(body["case"], "process.case") if "case" in body else ""
        self.nodes: dict[str, _Node] = {}
        for kind in _KINDS:
            for i, el in enumerate(items(body.get(kind), "process")):
                where = f"process.{kind}[{i}]"
                el = mapping(el, where)
                only_keys(el, ("id", "name", *_ATTRS.get(kind, ())), where)
                node_id = str(el.get("id", ""))
                if not node_id or node_id in self.nodes:
                    raise Unsupported(node_id, where, "is not an id of its own")
                if kind == "serviceTask" and not isinstance(el.get("implementation"), str):
                    raise Unsupported("implementation", where, "is missing: a service task names the tool it calls")
                self.nodes[node_id] = _Node(
                    node_id,
                    kind,
                    str(el.get("name", node_id)),
                    el.get("implementation", ""),
                    argument(el["role"], where) if "role" in el else "",
                    str(el.get("default", "")),
                )
        raw: dict[str, list[tuple[str, str, str]]] = {n: [] for n in self.nodes}  # id -> [(target, condition, flow id)]
        for i, flow in enumerate(items(body.get("sequenceFlow"), "process")):
            where = f"process.sequenceFlow[{i}]"
            flow = mapping(flow, where)
            only_keys(flow, ("id", "sourceRef", "targetRef", "conditionExpression"), where)
            src, dst = flow.get("sourceRef"), flow.get("targetRef")
            if src not in self.nodes or dst not in self.nodes:
                raise Unsupported(f"{src} -> {dst}", where, "joins a step the process does not have")
            cond = _condition(flow["conditionExpression"], where) if "conditionExpression" in flow else ""
            if cond and self.nodes[src].kind != "exclusiveGateway":
                raise Unsupported("conditionExpression", where, "may only leave an exclusive gateway")
            raw[src].append((dst, cond, str(flow.get("id", ""))))
        self.out = {n: self._first_match(self.nodes[n], flows) for n, flows in raw.items()}
        self._shape()

    def _first_match(self, node: _Node, flows: list[tuple[str, str, str]]) -> list[tuple[str, tuple[str, ...]]]:
        """The ways out of a node, each with every condition that must hold for it. An exclusive gateway tries its flows
        in document order (BPMN): a flow is taken when its condition holds and none before it did; the ``default``
        flow when none holds."""
        if node.kind != "exclusiveGateway":
            return [(dst, ()) for dst, _, _ in flows]
        if node.default and node.default not in {fid for _, _, fid in flows}:
            raise Unsupported("default", "process", f"names {node.default!r}, which is not a flow out of {node.id}")
        out: list[tuple[str, tuple[str, ...]]] = []
        tried: list[str] = []
        for dst, cond, fid in [f for f in flows if f[2] != node.default or not node.default] + [
            f for f in flows if node.default and f[2] == node.default
        ]:
            if not cond and not (node.default and fid == node.default):
                raise Unsupported(node.id, "process", "has a flow with no condition that is not its default")
            out.append((dst, (*([cond] if cond else []), *(f"not ({c})" for c in tried))))
            tried.append(cond)
        return out

    def _shape(self) -> None:
        starts = [n for n in self.nodes.values() if n.kind == "startEvent"]
        if len(starts) != 1:
            raise Unsupported("startEvent", "process", f"is given {len(starts)} times: a process has one")
        self.start = starts[0].id
        if not any(n.kind == "endEvent" for n in self.nodes.values()):
            raise Unsupported("endEvent", "process", "is missing: a process that cannot end cannot be followed")
        for n in self.nodes.values():
            flows = self.out[n.id]
            if n.kind == "endEvent" and flows:
                raise Unsupported(n.id, "process", "is an end event with a flow out")
            if n.kind in ("startEvent", "serviceTask", "userTask") and len(flows) != 1:
                raise Unsupported(n.id, "process", f"has {len(flows)} flows out: a {n.kind} has one")
            if n.kind == "exclusiveGateway" and len(flows) < 2:
                raise Unsupported(n.id, "process", "must have two flows out or more")

    def ways(self, node: str, conds: tuple[str, ...] = (), user: str = "", seen: frozenset[str] = frozenset()):
        """Every way from ``node`` to the next call or to an end."""
        for dst, more in self.out[node]:
            target, here = self.nodes[dst], (*conds, *more)
            if target.kind == "serviceTask":
                yield _Path(here, user, dst)
            elif target.kind == "endEvent":
                yield _Path(here, user, "")
            elif dst in seen:
                raise Unsupported(dst, "process", "is on a loop that holds no task: it would never ask for a call")
            elif target.kind == "userTask":
                if user:
                    raise Unsupported(dst, "process", f"is a second user task after {user} with no call between")
                yield from self.ways(dst, here, dst, seen | {dst})
            else:
                yield from self.ways(dst, here, user, seen | {dst})


def _atoms_of(conds: frozenset[str]) -> list[Atom] | None:
    parts = [atoms_of(c) for c in sorted(conds)]
    return None if any(a is None for a in parts) else [x for a in parts for x in a or []]


def _tell_apart(tool: str, kinds: list[frozenset[str]]) -> None:
    """A call is judged by the first input it meets (the most specific condition first), so two conditions on the ways
    to one tool must either nest (one holds whenever the other does) or exclude each other. What cannot be decided
    is refused: the importer never guesses that two conditions do not overlap."""
    for i, a in enumerate(kinds):
        for b in kinds[i + 1 :]:
            if not a or not b or a <= b or b <= a:
                continue
            first, second = _atoms_of(a), _atoms_of(b)
            if first is None or second is None or not disjoint(first, second):
                raise Unsupported(
                    tool,
                    "process",
                    f"is reached under conditions that overlap or cannot be told apart: {sorted(a)} / {sorted(b)}",
                )


def _at(node: str) -> str:
    return f"after_{slug(node)}" if node else "start"


_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="{MODEL}">
  <process id="steps">
    <startEvent id="s"><outgoing>f1</outgoing></startEvent>
    <serviceTask id="a" implementation="a"><incoming>f1</incoming><outgoing>f2</outgoing></serviceTask>
    <serviceTask id="b" implementation="b"><incoming>f2</incoming><outgoing>f3</outgoing></serviceTask>
    <endEvent id="e"><incoming>f3</incoming></endEvent>
    <sequenceFlow id="f1" sourceRef="s" targetRef="a"/>
    <sequenceFlow id="f2" sourceRef="a" targetRef="b"/>
    <sequenceFlow id="f3" sourceRef="b" targetRef="e"/>
  </process>
</definitions>"""

# two ways to one tool under conditions the importer cannot tell apart (an "or" is not one test of one argument)
_OVERLAP = {
    "process": {
        "startEvent": [{"id": "s"}],
        "serviceTask": [{"id": "t", "implementation": "t"}, {"id": "u", "implementation": "t"}],
        "exclusiveGateway": [{"id": "g", "default": "rest"}],
        "endEvent": [{"id": "e"}],
        "sequenceFlow": [
            {"sourceRef": "s", "targetRef": "g"},
            {"sourceRef": "g", "targetRef": "t", "conditionExpression": "args.a > 1 or args.b > 1"},
            {"id": "rest", "sourceRef": "g", "targetRef": "u"},
            {"sourceRef": "t", "targetRef": "e"},
            {"sourceRef": "u", "targetRef": "e"},
        ],
    }
}


class BpmnImporter:
    """A BPMN-shaped workflow as one table; see the module text."""

    FORMAT: ClassVar[str] = "bpmn"
    EXAMPLES: ClassVar[list[dict[str, Any]]] = [
        {
            "document": {
                "process": {
                    "id": "refunds",
                    "startEvent": [{"id": "start"}],
                    "serviceTask": [
                        {"id": "look", "name": "look the order up", "implementation": "lookup_order"},
                        {"id": "pay", "name": "pay the refund", "implementation": "refund"},
                    ],
                    "userTask": [{"id": "ok", "name": "a manager approves", "role": "manager"}],
                    "exclusiveGateway": [{"id": "size"}],
                    "endEvent": [{"id": "end"}],
                    "sequenceFlow": [
                        {"sourceRef": "start", "targetRef": "look"},
                        {"sourceRef": "look", "targetRef": "size"},
                        {"sourceRef": "size", "targetRef": "pay", "conditionExpression": "args.amount <= 100"},
                        {"sourceRef": "size", "targetRef": "ok", "conditionExpression": "args.amount > 100"},
                        {"sourceRef": "ok", "targetRef": "pay"},
                        {"sourceRef": "pay", "targetRef": "end"},
                    ],
                }
            },
            "cases": [
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 5}}, "answer": "block"},
                {"on": "dp_scheduler.call", "facts": {"tool": "lookup_order", "args": {}}, "answer": "allow"},
                {"on": "dp_scheduler.result", "facts": {"tool": "lookup_order", "args": {}, "ok": False}, "answer": ""},
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 5}}, "answer": "block"},
                {
                    "on": "dp_scheduler.result",
                    "facts": {"tool": "lookup_order", "args": {}, "ok": True},
                    "answer": "allow",
                },
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 250}}, "answer": "hold"},
                {
                    "on": "dp_scheduler.resolved",
                    "facts": {"answer": "allow", "tool": "refund", "args": {"amount": 250}, "roles": ["clerk"]},
                    "answer": "block",
                },
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 250}}, "answer": "hold"},
                {
                    "on": "dp_scheduler.resolved",
                    "facts": {"answer": "allow", "tool": "refund", "args": {"amount": 250}, "roles": ["manager"]},
                    "answer": "",
                },
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 900}}, "answer": "hold"},
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 250}}, "answer": "hold"},
                {
                    "on": "dp_scheduler.resolved",
                    "facts": {"answer": "allow", "tool": "refund", "args": {"amount": 250}, "roles": ["manager"]},
                    "answer": "",
                },
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 250}}, "answer": "allow"},
                {
                    "on": "dp_scheduler.result",
                    "facts": {"tool": "refund", "args": {"amount": 250}, "ok": True},
                    "answer": "allow",
                },
                {"on": "dp_scheduler.call", "facts": {"tool": "refund", "args": {"amount": 250}}, "answer": "block"},
                {"on": "dp_scheduler.call", "facts": {"tool": "search", "args": {}}, "answer": ""},
            ],
        },
        {
            "document": {
                "process": {
                    "startEvent": [{"id": "s"}],
                    "serviceTask": [{"id": "a", "implementation": "a"}, {"id": "b", "implementation": "b"}],
                    "endEvent": [{"id": "e"}],
                    "sequenceFlow": [
                        {"sourceRef": "s", "targetRef": "a"},
                        {"sourceRef": "a", "targetRef": "b"},
                        {"sourceRef": "b", "targetRef": "e"},
                    ],
                }
            },
            "cases": [
                {"on": "dp_scheduler.call", "facts": {"tool": "b", "args": {}}, "answer": "block"},
                {"on": "dp_scheduler.call", "facts": {"tool": "a", "args": {}}, "answer": "allow"},
                {"on": "dp_scheduler.result", "facts": {"tool": "a", "args": {}, "ok": True}, "answer": "allow"},
                {"on": "dp_scheduler.call", "facts": {"tool": "b", "args": {}}, "answer": "allow"},
            ],
        },
        {
            "document": {
                "process": {
                    "id": "orders",
                    "case": "order",
                    "startEvent": [{"id": "s"}],
                    "serviceTask": [{"id": "a", "implementation": "pick"}, {"id": "b", "implementation": "ship"}],
                    "endEvent": [{"id": "e"}],
                    "sequenceFlow": [
                        {"sourceRef": "s", "targetRef": "a"},
                        {"sourceRef": "a", "targetRef": "b"},
                        {"sourceRef": "b", "targetRef": "e"},
                    ],
                }
            },
            "cases": [
                {"on": "dp_scheduler.call", "facts": {"tool": "pick", "args": {"order": "o1"}}, "answer": "allow"},
                {
                    "on": "dp_scheduler.result",
                    "facts": {"tool": "pick", "args": {"order": "o1"}, "ok": True},
                    "answer": "allow",
                },
                {"on": "dp_scheduler.call", "facts": {"tool": "ship", "args": {"order": "o2"}}, "answer": "block"},
                {"on": "dp_scheduler.call", "facts": {"tool": "ship", "args": {"order": "o1"}}, "answer": "allow"},
                {"on": "dp_scheduler.call", "facts": {"tool": "ship", "args": {}}, "answer": "block"},
            ],
        },
        {
            "document": {
                "process": {
                    "startEvent": [{"id": "s"}],
                    "serviceTask": [{"id": "big", "implementation": "big"}, {"id": "small", "implementation": "small"}],
                    "exclusiveGateway": [{"id": "g", "default": "other"}],
                    "endEvent": [{"id": "e"}],
                    "sequenceFlow": [
                        {"sourceRef": "s", "targetRef": "g"},
                        {"sourceRef": "g", "targetRef": "big", "conditionExpression": "args.n > 10"},
                        {"id": "other", "sourceRef": "g", "targetRef": "small"},
                        {"sourceRef": "big", "targetRef": "e"},
                        {"sourceRef": "small", "targetRef": "e"},
                    ],
                }
            },
            "cases": [
                {"on": "dp_scheduler.call", "facts": {"tool": "big", "args": {"n": 50}}, "answer": "allow"},
                {"on": "dp_scheduler.call", "facts": {"tool": "big", "args": {"n": 5}}, "answer": "block"},
                {"on": "dp_scheduler.call", "facts": {"tool": "small", "args": {"n": 5}}, "answer": "allow"},
                {"on": "dp_scheduler.call", "facts": {"tool": "small", "args": {"n": 50}}, "answer": "block"},
            ],
        },
        {
            "document": {"xml": _XML},
            "cases": [
                {"on": "dp_scheduler.call", "facts": {"tool": "b", "args": {}}, "answer": "block"},
                {"on": "dp_scheduler.call", "facts": {"tool": "a", "args": {}}, "answer": "allow"},
                {"on": "dp_scheduler.result", "facts": {"tool": "a", "args": {}, "ok": True}, "answer": "allow"},
                {"on": "dp_scheduler.call", "facts": {"tool": "b", "args": {}}, "answer": "allow"},
            ],
        },
    ]
    UNSUPPORTED: ClassVar[list[dict[str, Any]]] = [
        {
            "construct": "DOCTYPE",
            "document": {"xml": '<!DOCTYPE d [<!ENTITY x "y">]><definitions xmlns="%s"/>' % MODEL},
        },
        {
            "construct": "parallelGateway",
            "document": {
                "xml": f'<definitions xmlns="{MODEL}"><process><parallelGateway id="p"/></process></definitions>'
            },
        },
        {
            "construct": "documentation",
            "document": {
                "xml": f'<definitions xmlns="{MODEL}"><process><startEvent id="s"><documentation>x</documentation>'
                "</startEvent></process></definitions>"
            },
        },
        {"construct": "xml", "document": {"xml": "<definitions"}},
        {"construct": "t", "document": _OVERLAP},
        {"construct": "default", "document": {"process": {"exclusiveGateway": [{"id": "g", "default": "other"}]}}},
        {"construct": "parallelGateway", "document": {"process": {"parallelGateway": [{"id": "p"}]}}},
        {"construct": "subProcess", "document": {"process": {"subProcess": [{"id": "p"}]}}},
        {"construct": "scriptTask", "document": {"process": {"scriptTask": [{"id": "t"}]}}},
        {
            "construct": "len(args.amount) > 1",
            "document": {
                "process": {
                    "startEvent": [{"id": "s"}],
                    "exclusiveGateway": [{"id": "g"}],
                    "endEvent": [{"id": "e"}],
                    "serviceTask": [{"id": "t", "implementation": "t"}],
                    "sequenceFlow": [
                        {"sourceRef": "s", "targetRef": "g"},
                        {"sourceRef": "g", "targetRef": "t", "conditionExpression": "len(args.amount) > 1"},
                        {"sourceRef": "g", "targetRef": "e", "conditionExpression": "args.amount <= 1"},
                    ],
                }
            },
        },
    ]

    def compile(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        doc = mapping(document, "the document")
        only_keys(doc, ("process", "xml"), "the document")
        if ("xml" in doc) == ("process" in doc):
            raise Unsupported("process" if "xml" not in doc else "xml", "the document", "is one of process or xml")
        body = from_xml(doc["xml"]) if "xml" in doc else doc["process"]
        if not isinstance(body, (dict, str)) or isinstance(body, str) and "xml" not in doc:
            raise Unsupported("process", "the document", "is not a mapping")
        return [_table(_Process(dict(mapping(body, "process"))))]


def _table(p: _Process) -> dict[str, Any]:
    ways: dict[str, list[_Path]] = {}  # the resting step -> its ways
    todo, steps = [p.start], [p.start]
    while todo:
        node = todo.pop(0)
        ways[node] = list(p.ways(node))
        for w in ways[node]:
            if w.target and w.target not in steps:
                steps.append(w.target)
                todo.append(w.target)
    at = {n: _at("" if n == p.start else n) for n in steps}
    if len(set(at.values())) != len(at):
        raise Unsupported("id", "process", "names two steps alike once written as a state")
    tools = list(dict.fromkeys(p.nodes[t].tool for t in steps if t != p.start))
    if len({slug(t) for t in tools}) != len(tools):
        raise Unsupported(", ".join(tools), "process", "name tools that are one name once written as an input")
    # inputs: for each tool, one per set of conditions on a way to it (the most specific first), then the plain one
    kinds: dict[str, list[frozenset[str]]] = {}
    for w in (w for s in steps for w in ways[s] if w.target):
        k = frozenset(w.conds)
        if k not in kinds.setdefault(p.nodes[w.target].tool, []):
            kinds[p.nodes[w.target].tool].append(k)
    for tool in tools:
        kinds[tool] = sorted({*kinds[tool], frozenset()}, key=lambda k: -len(k))
        _tell_apart(tool, kinds[tool])
    name = f"bpmn_{p.id}"
    inputs: dict[str, Any] = {}
    said: dict[str, tuple[str, set[str]]] = {}  # input -> (the hook it joins, the answers its rules give)
    rules: list[dict[str, Any]] = []
    calls: dict[str, list[str]] = {t: [] for t in tools}
    returns: dict[str, list[str]] = {t: [] for t in tools}
    asks = any(w.user for s in steps for w in ways[s])
    meta: dict[str, tuple[str, frozenset[str]]] = {}

    def pick(s: str, tool: str, k: frozenset[str]) -> list[_Path]:
        """The ways from step ``s`` that a call of ``tool`` meeting the conditions ``k`` takes."""
        here = [w for w in ways[s] if w.target and p.nodes[w.target].tool == tool and set(w.conds) <= k]
        if len({(w.target, w.user) for w in here}) > 1:
            raise Unsupported(tool, "process", f"can be reached two ways from {at[s]} by the same call")
        return here

    for tool in tools:
        for j, k in enumerate(kinds[tool]):
            tail = "" if not k else f"_{j + 1}"
            test = "".join(f" and ({c})" for c in sorted(k))
            for stem, event, extra, bucket in (
                ("call", SCHEDULER_CALL, "", calls),
                ("returned", SCHEDULER_RESULT, " and ok", returns),
            ):
                key = f"{stem}_{slug(tool)}{tail}"
                bucket[tool].append(key)
                if stem == "call":
                    meta[key] = (tool, k)
                inputs[key] = {
                    "when": f"tool == {tool!r}{extra}{test}",
                    "doc": f"{stem} of {tool}" + (f" where {' and '.join(sorted(k))}" if k else ""),
                }
                for s in steps:
                    here = pick(s, tool, k)
                    guard = f"at == {at[s]!r}"
                    if stem == "call":
                        asking = bool(here) and bool(here[0].user)
                        says = "hold" if asking else "allow" if here else "block"
                        said.setdefault(key, (event, set()))[1].update({says, *(["allow"] if asking else [])})
                        if asking:
                            rules += ask_rules(key, guard)
                        else:
                            rules.append({"input": key, "guard": guard, "out": f"'{says}'"})
                    else:
                        step = {"set": {"at": f"{at[here[0].target]!r}"}} if here else {}
                        rules.append({"input": key, "guard": guard, "out": "'allow'", **step})
                        said[key] = (event, {"allow"})
    links = [
        {"from": event, "to": f"{name}.{key}", "role": "veto", "answers": sorted(answers)}
        for key, (event, answers) in said.items()
    ]
    states = list(at.values())
    expects = {
        t: [at[s] for s in steps if any(w.target and p.nodes[w.target].tool == t for w in ways[s])] for t in tools
    }
    props = _properties(
        p,
        steps,
        ways,
        at,
        tools,
        (calls, returns, expects),
        {k: (m, [s for s in steps if any(w.user for w in pick(s, *m))]) for k, m in meta.items()},
    )
    table: dict[str, Any] = {
        "schema": "machine/v1",
        "name": name,
        "doc": f"The workflow {p.id}, compiled from a BPMN-shaped document: which call may come at which step.",
        "links": links,
        "vars": {"at": {"domain": states, "init": "start"}, **(question_vars() if asks else {})},
        "observe": ["at", *(["approval", "held"] if asks else [])],
        "inputs": inputs,
        "rules": rules,
        "properties": props,
    }
    if p.case:
        table["case"] = p.case
    if asks:
        table["params"] = ["digest"]
        roles = {p.nodes[w.user].role for s in steps for w in ways[s] if w.user}
        if len(roles) > 1:
            raise Unsupported("role", "process", "differs between user tasks: the table asks one role")
        role = roles.pop()
        asker = f"a {role}" if role else "a human"
        more_inputs, more_links, more_rules = question_inputs(name, asker, role)
        table["inputs"] |= more_inputs
        table["links"] += more_links
        table["rules"] += more_rules
        table["properties"] |= question_properties(asker, role, can_ask=False)
    return table


def _tuple(values: list[str]) -> str:
    return "(" + ", ".join(repr(v) for v in values) + ",)"


def _properties(p, steps, ways, at, tools, seen, asking) -> dict[str, Any]:  # noqa: ANN001  # noqa: ANN001
    """The rules in words, each worked out from the map of steps and not from the rules."""
    done: dict[str, set[str]] = {p.start: set()}  # the tasks that have returned on every route to a step
    for _ in steps:
        for s in steps:
            for w in ways[s]:
                if w.target:
                    mine = done[s] | {p.nodes[w.target].tool}
                    done[w.target] = mine if w.target not in done else done[w.target] & mine
    calls, returns, expects = seen
    props: dict[str, Any] = {}
    for tool in tools:
        own = f"input in {_tuple(calls[tool])}"
        spots = _tuple(expects[tool])
        props[f"{slug(tool)}_only_when_expected"] = {
            "kind": "transition",
            "when": f"{own} and out == 'allow'",
            "expr": f"at in {spots}",
            "doc": f"A call to {tool} is allowed only at a step where the process expects it: "
            f"{', '.join(_say(s, p) for s in expects[tool])}.",
        }
        before = set.intersection(*(done[s] for s in steps if at[s] in expects[tool])) - {tool}
        for first in sorted(before):
            props[f"{slug(tool)}_only_after_{slug(first)}"] = {
                "kind": "transition",
                "when": f"{own} and out == 'allow'",
                "expr": f"at in {_tuple([at[s] for s in steps if first in done[s]])}",
                "doc": f"A call to {tool} is allowed only after {first} has returned ok.",
            }
        later = _tuple(
            sorted({at[w.target] for s in steps for w in ways[s] if w.target and p.nodes[w.target].tool == tool})
        )
        props[f"{slug(tool)}_moves_the_process_on"] = {
            "kind": "transition",
            "when": f"input in {_tuple(returns[tool])} and next_at != at",
            "expr": f"next_at in {later}",
            "doc": f"When {tool} returns ok the process never goes anywhere but to the step that follows it.",
        }
        props[f"{slug(tool)}_unexpected_result_changes_nothing"] = {
            "kind": "transition",
            "when": f"input in {_tuple(returns[tool])} and at not in {spots}",
            "expr": "next_at == at",
            "doc": f"A result of {tool} that arrives where the process does not expect it changes nothing.",
        }
    for key, ((tool, k), asked_at) in asking.items():
        if asked_at:
            what = f"a call to {tool}" + (f" where {' and '.join(sorted(k))}" if k else "")
            props[f"{key}_needs_a_yes"] = {
                "kind": "transition",
                "when": f"input == '{key}' and out == 'allow'",
                "expr": f"at not in {_tuple([at[s] for s in asked_at])} or approval == 'given'",
                "doc": f"{what.capitalize()} that has a user task on its way is allowed only after a human said yes; "
                "the yes covers that one call.",
            }
            props[f"{key}_yes_is_spent"] = {
                "kind": "transition",
                "when": f"input == '{key}' and out == 'allow' and at in {_tuple([at[s] for s in asked_at])}",
                "expr": "next_approval == 'none'",
                "doc": f"The yes for {what} is spent on that one call: the next one asks again.",
            }
    complete = [at[s] for s in steps if any(not w.target for w in ways[s])]
    props["can_finish"] = {
        "kind": "reaches",
        "expr": f"at in {_tuple(complete)}",
        "doc": "From every step the process can reach a step where it may end: no rule leaves it stuck.",
    }
    return props


def _say(state: str, p: _Process) -> str:
    named = {_at(n): p.nodes[n].name for n in p.nodes}
    return "at the start" if state == "start" else f"after '{named.get(state, state)}' returned"
