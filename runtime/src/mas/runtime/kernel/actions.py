#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The steps and words of ``kernel.yaml`` that are written in the table: a list of small actions, compiled once.

A step that only moves the state (a field of the product state, a peer, an operation of a store) or tells the outside
that something happened (a coordination hook, a log line) has no Python body: ``steps`` of the table names it and lists
what it does. A word (what the kernel sends) that is a symbol built from constants and facts is the same, in ``words``.
What a step needs from the carrier is a ``$name`` (a path read on the carrier: ``$cid``, ``$event.correlation_id``).

Actions of a step::

    set: {field: value}        a field of the product state (``dp`` and ``ctrl`` by their name)
    peer: event                a peer event of ``peers.yaml`` (``with``: its arguments)
    apply: store.op            an operation of the calls, holds or facts store (``with``: its arguments)
    ledger: placeholder        the run ledger answers a call that did not run (``with``: the row); ``interrupted`` as a
                               value answers the calls a pause or an abort cut off and gives the ids it answered
    end_turn: all | keep_holds nothing of the turn stays (``keep_holds``: a call held for a human does)
    coord: hook                tell the coordination the kernel reached ``hook``
    call: function             a function of ``functions`` of the table, on the state (``with``: its other arguments)
    log: level                 a line of the log (``logger``, ``text``, ``with``: its arguments)
    let: {name: value}         an attribute of the carrier (what later actions of the row read as ``$name``)
    follow: [key, ...]         the step answers the key of the row that follows
    when_eq: [a, b]            (on any action) the action runs only when the two values are equal (``when_ne``: differ)
    run: step                  another step of the carrier, by name
    say: word                  a word of the carrier, by name

Actions of a word: ``make: Symbol`` (``with``: its fields), ``append: value`` (a symbol worked out by a function),
``emit: name`` (the symbols a step left in ``name``),
``ask`` (a request to the human: ``id``, ``question``, ``kind``, the ``choices`` offered, what ``pending`` is about and
the ``data`` it carries, a mapping of values or one expression; the request is completed with the context of the tool
call it is about) or ``nothing``.

A step is compiled to one straight function (the code of the actions, in order, with the constants of the table in it):
a step of the table costs what the hand-written step cost. A step also says what it may write (``writes`` of a claim):
the compiler derives it from the actions, so a claim fails when a step gains or loses one.
"""

from __future__ import annotations

import importlib
import logging
import re
import sys
from collections.abc import Callable
from typing import Any

from mas.runtime.kernel.coord_hook import CoordHook, coord  # noqa: F401 - read as ``_actions.coord`` by the steps
from mas.runtime.kernel.hitl_request import enrich_hitl_request
from mas.runtime.kernel.state import (
    STORE_FIELDS,
    DpState,
    LifecycleState,
    QProduct,
    end_turn,  # noqa: F401 - read as ``_actions.end_turn`` by the steps
    reset_turn_scope,
)
from mas.runtime.schema import egress as _egress
from mas.runtime.schema.hitl import HitlQuestionType, HitlResolveChoice

Step = Callable[[Any], None]
_ENUMS: dict[str, Any] = {"dp": DpState, "ctrl": LifecycleState}
_SYMBOLS = {n: getattr(_egress, n) for n in ("RaiseBoundaryError", "RequestCtxAssembly", "InvokeEngineIo", "NoOp")}
_BUILTIN = {"reset_turn_scope": reset_turn_scope}
_EXPR = frozenset({"fn", "apply", "ledger", "alloc", "first", "update", "yes", "bool", "tuple", "dict", "cat"})
_LEDGER = {
    "placeholder": "append_placeholder",
    "interrupted": "interrupted",
    "append": "append",
    "append_inflight": "append_inflight",
}
_QFIELDS = frozenset(QProduct.__dataclass_fields__) | frozenset(STORE_FIELDS)
_PATH = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class _Code:
    """The source of one function, and the names it needs besides the carrier."""

    def __init__(self, functions: dict[str, Callable]) -> None:
        self.lines: list[str] = []
        self.names: dict[str, Any] = {"_actions": sys.modules[__name__]}
        self.functions = functions

    def bind(self, value: Any) -> str:
        name = f"_k{len(self.names)}"
        self.names[name] = value
        return name

    def value(self, raw: Any) -> str:
        """The source of a value of the table: ``$path`` is read on the carrier, anything else is a constant."""
        if isinstance(raw, str) and raw.startswith("$"):
            if not _PATH.match(raw[1:]):
                raise ValueError(f"{raw} is not a path on the carrier")
            return "c." + raw[1:]
        if isinstance(raw, dict) and next(iter(raw), None) in _EXPR:
            return self.expr(raw)
        if not isinstance(raw, (str, int, float, bool, type(None), list, dict)):
            raise ValueError(f"{raw!r} is not a value of the table")
        return repr(raw)

    def expr(self, raw: dict[str, Any]) -> str:
        """A value worked out from others: ``fn`` (a pure function of ``functions``), ``apply`` (the answer of a store
        operation), ``ledger`` (the answer of an operation of the run ledger), ``alloc`` (a new correlation id),
        ``first`` (the first that is not empty), ``update`` (a copy of an event with fields changed), ``bool``,
        ``yes`` (the word yes or no), ``tuple``, ``dict`` (a copy as a plain mapping) and ``cat`` (the text of the parts
        joined)."""
        (kind, arg), with_ = next(iter(raw.items())), raw.get("with")
        if kind == "fn":
            args = ", ".join(self.value(v) for v in (with_ or ()))
            return f"{self.bind(self.functions[arg])}({args})"
        if kind == "apply":
            store, _, op = str(arg).partition(".")
            return f"q.apply({store!r}, {op!r}{self.more(with_)})"
        if kind == "ledger":
            return f"c.run.{_LEDGER[arg]}({self.kwargs(with_)})"
        if kind == "alloc":
            return "c.run.allocate_correlation_id()"
        if kind == "first":
            return "(" + " or ".join(self.value(v) for v in arg) + ")"
        if kind == "update":
            fields = ", ".join(f"{k!r}: {self.value(v)}" for k, v in (with_ or {}).items())
            return f"{self.value(arg)}.model_copy(update={{{fields}}})"
        if kind == "yes":
            return f'("yes" if {self.value(arg)} else "no")'
        if kind == "cat":
            return "(" + " + ".join(self.value(v) for v in arg) + ")"
        return f"{kind}({self.value(arg)})"  # bool, tuple

    def kwargs(self, spec: dict[str, Any] | None) -> str:
        out = []
        for key, raw in (spec or {}).items():
            if not _NAME.match(key):
                raise ValueError(f"{key} is not an argument name")
            out.append(f"{key}={self.value(raw)}")
        return ", ".join(out)

    def more(self, spec: dict[str, Any] | None) -> str:
        """The keyword arguments to add after the positional ones of a call (nothing when there are none)."""
        return f", {self.kwargs(spec)}" if spec else ""

    def build(self, name: str) -> Step:
        source = f"def {name}(c):\n    q = c.q\n" + "\n".join(f"    {line}" for line in self.lines) + "\n"
        space: dict[str, Any] = dict(self.names)
        exec(compile(source, f"<kernel.yaml step {name}>", "exec"), space)  # noqa: S102 - code made from the table
        return space[name]  # type: ignore[no-any-return]


def _action(code: _Code, action: dict[str, Any], stores: dict[str, Any]) -> str:
    """Add one action of a step to ``code``; the name of what it writes."""
    with_ = action.get("with")
    for guard, op in (("when_eq", "=="), ("when_ne", "!=")):
        if guard not in action:
            continue
        left, right = action[guard]  # the action runs only when the two values are equal (or differ)
        start = len(code.lines)
        wrote = _action(code, {k: v for k, v in action.items() if k != guard}, stores)
        code.lines[start:] = [
            f"if {code.value(left)} {op} {code.value(right)}:",
            *(f"    {x}" for x in code.lines[start:]),
        ]
        return wrote
    if "let" in action:
        ((name, raw),) = action["let"].items()
        if not _NAME.match(name):
            raise ValueError(f"{name} is not a name")
        code.lines.append(f"c.{name} = {code.value(raw)}")
        return f"let.{name}"
    if "follow" in action:  # the step answers the key of the row that follows
        said = action["follow"]
        code.lines.append(
            f"return {code.value(said)}"
            if isinstance(said, dict)
            else f"return ({', '.join(code.value(v) for v in said)},)"
        )
        return "follow"
    if "set" in action:
        ((field, raw),) = action["set"].items()
        if field not in _QFIELDS:
            raise ValueError(f"set: the state has no field {field}")
        value = code.bind(_ENUMS[field][raw]) if field in _ENUMS else code.value(raw)
        code.lines.append(f"q.assign({field!r}, {value})" if field in STORE_FIELDS else f"q.{field} = {value}")
        return f"q.{field}"
    if "peer" in action:
        event = action["peer"]
        code.lines.append(f"q.peer({event!r}" + code.more(with_) + ")")
        return f"peer.{event}"
    if "apply" in action:
        store, _, op = str(action["apply"]).partition(".")
        if op not in stores[store].ops:
            raise ValueError(f"apply: the store {store} has no operation {op}")
        code.lines.append(f"q.apply({store!r}, {op!r}" + code.more(with_) + ")")
        return f"{store}.{op}"
    if "ledger" in action:
        code.lines.append(f"c.run.{_LEDGER[action['ledger']]}({code.kwargs(with_)})")
        return f"ledger.{action['ledger']}"
    if "end_turn" in action:
        keep = {"all": False, "keep_holds": True}[action["end_turn"]]
        code.lines.append(f"_actions.end_turn(q, keep_holds={keep})")  # looked up when it runs: a test may swap it
        return f"turn.end_{action['end_turn']}"
    if "coord" in action:
        hook = action["coord"]
        if hook not in CoordHook.__dict__:
            raise ValueError(f"coord: {hook} is not a hook of the coordination")
        code.lines.append(f"_actions.coord({hook!r}, q)")
        return f"coord.{hook}"
    if "call" in action:
        name = action["call"]
        fn = code.functions.get(name) or _BUILTIN[name]
        code.lines.append(f"{code.bind(fn)}(q" + "".join(f", {code.value(v)}" for v in (with_ or ())) + ")")
        return f"call.{name}"
    if "log" in action:
        level = getattr(logging, str(action["log"]).upper())
        log = code.bind(logging.getLogger(action["logger"]))
        code.lines.append(
            f"{log}.log({level}, {action['text']!r}" + "".join(f", {code.value(v)}" for v in (with_ or ())) + ")"
        )
        return "log"
    if "run" in action:
        code.lines.append(f"c.steps[{action['run']!r}](c)")
        return f"run.{action['run']}"
    if "say" in action:
        code.lines.append(f"c.words[{action['say']!r}](c)")
        return f"say.{action['say']}"
    raise ValueError(f"a step has an action it does not know: {sorted(action)}")


def load_functions(functions: dict[str, str]) -> dict[str, Callable]:
    """The pure functions ``functions`` of the table names (``module:function``)."""
    named = {n: body.split(":") for n, body in functions.items()}
    return {n: getattr(importlib.import_module(module), name) for n, (module, name) in named.items()}


def compile_steps(
    table: dict[str, list[dict[str, Any]]], fns: dict[str, Callable], stores: dict[str, Any]
) -> tuple[dict[str, Step], dict[str, frozenset[str]]]:
    """Every step of ``steps`` of the table as a function of the carrier, and what each one writes."""
    out: dict[str, Step] = {}
    writes: dict[str, frozenset[str]] = {}
    for name, actions in table.items():
        if not _NAME.match(name):
            raise ValueError(f"{name} is not a step name")
        code, wrote = _Code(fns), set()
        for action in actions:
            # ``set: {a: 1, b: 2}`` is two actions, in the order written
            for one in [{**action, "set": {k: v}} for k, v in action["set"].items()] if "set" in action else [action]:
                wrote.add(_action(code, one, stores))
        out[name], writes[name] = code.build(name), frozenset(wrote)
    return out, writes


def _ask(code: _Code, body: dict[str, Any]) -> str:
    """The source of a word that sends a request to the human (``ask``)."""
    choices = [HitlResolveChoice[n] for n in body["choices"]]
    data = body["data"]
    if isinstance(data, dict) and next(iter(data), None) not in _EXPR:
        data = "{" + ", ".join(f"{k!r}: {code.value(v)}" for k, v in data.items()) + "}"
    else:
        data = code.value(data)
    request = (
        f"{code.bind(_egress.EmitHitlRequest)}(request_id={code.value(body['id'])}, "
        f"question_type={code.bind(HitlQuestionType[body['kind']])}, question={code.value(body['question'])}, "
        f"choices={[c.value.title() for c in choices]!r}, pending_schedule={code.value(body['pending'])}, "
        f"offered_actions={code.bind(choices)}, context_data={data})"
    )
    return f"c.out.append({code.bind(enrich_hitl_request)}({request}, q=q))"


def compile_words(table: dict[str, dict[str, Any]], functions: dict[str, Callable] | None = None) -> dict[str, Step]:
    """Every word of ``words`` of the table as a function of the carrier that adds its symbols to ``c.out``."""
    out: dict[str, Step] = {}
    for name, body in table.items():
        code = _Code(functions or {})
        if "ask" in body:
            code.lines.append(_ask(code, body["ask"]))
        elif "append" in body:
            code.lines.append(f"c.out.append({code.value(body['append'])})")
        elif "make" in body:
            code.lines.append(f"c.out.append({code.bind(_SYMBOLS[body['make']])}({code.kwargs(body.get('with'))}))")
        elif "emit" in body:
            if not _PATH.match(body["emit"]):
                raise ValueError(f"{body['emit']} is not a path on the carrier")
            code.lines.append(f"c.out.extend(c.{body['emit']} or ())")
        elif body.get("nothing"):
            code.lines.append("pass")
        else:
            raise ValueError(f"a word has an action it does not know: {sorted(body)}")
        out[name] = code.build(name)
    return out


def check_writes(claims: dict[str, Any], writes: dict[str, frozenset[str]]) -> list[str]:
    """The claims about what a step writes (``step`` and ``writes``) that the compiled steps do not keep."""
    out = []
    for name, claim in claims.items():
        if "step" not in claim:
            continue
        got = writes.get(claim["step"])
        if got is None:
            out.append(f"claim {name}: the table has no step {claim['step']}")
        elif got != frozenset(claim["writes"]):
            out.append(f"claim {name}: step {claim['step']} writes {sorted(got)}, not {sorted(claim['writes'])}")
    return out
