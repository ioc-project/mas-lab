#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""BPMN 2.0 XML read into the mapping the ``bpmn`` importer takes, with a parser that expands nothing.

The parser (``expat``, from the standard library) is set to refuse any DOCTYPE, so no entity (internal or external) is
declared or expanded and nothing is fetched. Only the elements the importer reads are accepted, in BPMN's model
namespace; the diagram section (``BPMNDiagram``: where the shapes are drawn) holds no meaning for a table and is the one
thing skipped, by name. Two attributes of this importer's own namespace (``urn:mas-lab:bpmn``) say what BPMN has no
word for: ``case`` on a process (the argument that names the case) and ``role`` on a user task.
"""

from __future__ import annotations

from typing import Any
from xml.parsers import expat

from mas.runtime.contracts.policy_importer import Unsupported

MODEL = "http://www.omg.org/spec/BPMN/20100524/MODEL"
DIAGRAM = "http://www.omg.org/spec/BPMN/20100524/DI"
MAS = "urn:mas-lab:bpmn"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
_KINDS = ("startEvent", "endEvent", "serviceTask", "userTask", "exclusiveGateway")


class _El:
    def __init__(self, ns: str, tag: str, attrs: dict[str, str]) -> None:
        self.ns, self.tag, self.attrs = ns, tag, attrs
        self.kids: list[_El] = []
        self.text = ""

    def say(self) -> str:
        return self.tag if self.ns == MODEL else f"{self.ns} {self.tag}".strip()


def _parse(text: str) -> _El:
    stack: list[_El] = []
    done: list[_El] = []
    skipping = [0]

    def refuse(*_: Any) -> None:
        raise Unsupported("DOCTYPE", "the XML", "is refused: no entity is declared or expanded")

    def start(name: str, attrs: dict[str, str]) -> None:
        ns, _, tag = name.rpartition(" ")
        if skipping[0] or (ns == DIAGRAM and tag == "BPMNDiagram"):
            skipping[0] += 1
            return
        el = _El(ns, tag, attrs)
        if stack:
            stack[-1].kids.append(el)
        stack.append(el)

    def end(_name: str) -> None:
        if skipping[0]:
            skipping[0] -= 1
        else:
            done.append(stack.pop())

    def chars(data: str) -> None:
        if stack and not skipping[0]:
            stack[-1].text += data

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, chars
    try:
        parser.Parse(text, True)
    except expat.ExpatError:
        raise Unsupported("xml", "the document", "is not well formed XML") from None
    return done[-1]


def _attrs(el: _El, where: str, own: tuple[str, ...] = ()) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in el.attrs.items():
        if key.startswith(MAS + " ") and key.split(" ", 1)[1] in own:
            out[key.split(" ", 1)[1]] = value
        elif " " in key:
            if key != f"{XSI} type":
                raise Unsupported(key, where)
        else:
            out[key] = value
    return out


def from_xml(text: str) -> dict[str, Any]:
    """The ``process`` mapping of a BPMN 2.0 XML text; a construct it does not read is refused by name."""
    root = _parse(text)
    if (root.ns, root.tag) != (MODEL, "definitions"):
        raise Unsupported(root.say(), "the XML", "is not a BPMN definitions element")
    for el in root.kids:
        if (el.ns, el.tag) != (MODEL, "process"):
            raise Unsupported(el.say(), "definitions", "is not read: only a process")
    procs = root.kids
    if len(procs) != 1:
        raise Unsupported("process", "definitions", f"is given {len(procs)} times: the importer reads one")
    proc = procs[0]
    out: dict[str, Any] = _attrs(proc, "process", ("case",))
    flows: list[dict[str, Any]] = []
    listed: dict[str, dict[str, set[str]]] = {}
    for el in proc.kids:
        where = f"process.{el.tag}"
        if el.ns != MODEL or el.tag not in (*_KINDS, "sequenceFlow"):
            raise Unsupported(el.say(), "process", "is not read")
        body = _attrs(el, where, ("role",))
        for kid in el.kids:
            if el.tag == "sequenceFlow" and (kid.ns, kid.tag) == (MODEL, "conditionExpression") and not kid.kids:
                if "conditionExpression" in body:
                    raise Unsupported("conditionExpression", where, "is given twice")
                _attrs(kid, f"{where}.conditionExpression")
                body["conditionExpression"] = kid.text.strip()
            elif el.tag != "sequenceFlow" and kid.ns == MODEL and kid.tag in ("incoming", "outgoing") and not kid.kids:
                listed.setdefault(str(body.get("id", "")), {"incoming": set(), "outgoing": set()})[kid.tag].add(
                    kid.text.strip()
                )
            else:
                raise Unsupported(kid.say(), where, "is not read")
        (flows if el.tag == "sequenceFlow" else out.setdefault(el.tag, [])).append(body)
    out["sequenceFlow"] = flows
    for node, sides in listed.items():  # incoming and outgoing repeat what the flows say: they must agree
        for side, ref in (("incoming", "targetRef"), ("outgoing", "sourceRef")):
            if sides[side] != {f.get("id") for f in flows if f.get(ref) == node}:
                raise Unsupported(side, f"process {node}", "does not match the sequence flows")
    return out
