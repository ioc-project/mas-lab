#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wire format of the seam: a command and an answer as bytes, and the kinds of command.

The kernel takes an answer (an ingress symbol) and gives commands (egress symbols); an executor takes a command and
gives answers. Both are immutable values, written as canonical JSON so that a recorded run can be compared byte for
byte and replayed by another implementation: keys sorted, no space, UTF-8, no ``NaN``, no integer beyond 2**53, and
``decode(encode(x)) == x``. The kind of a command is its class name followed by its ``op`` when it has one
(``InvokeEngineIo.LLM_CALL``): the unit an executor is registered for.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from typing import Any, get_args

from mas.runtime.schema.egress import EgressSymbol
from mas.runtime.schema.ingress import IngressSymbol
from pydantic import BaseModel, TypeAdapter

MAX_INT = 2**53
#: The command the kernel gives to say it has nothing to ask: nobody executes it.
NOTHING = "NoOp"


def _classes(union: Any) -> dict[str, type[BaseModel]]:
    return {c.__name__: c for c in get_args(get_args(union)[0])}


COMMANDS = _classes(EgressSymbol)
ANSWERS = _classes(IngressSymbol)


def kind_of(symbol: BaseModel) -> str:
    """``InvokeEngineIo.TOOL_CALL``, ``EmitHitlRequest``: what executes a command, what an answer is."""
    op = getattr(symbol, "op", None)
    name = type(symbol).__name__
    return f"{name}.{op}" if op else name


def command_kinds() -> list[str]:
    """Every kind of command the kernel can give, in the order of the schema (the ops of a call each their own)."""
    out: list[str] = []
    for name, cls in COMMANDS.items():
        ops = get_args(cls.model_fields["op"].annotation) if "op" in cls.model_fields else ()
        out += [f"{name}.{op}" for op in ops] or [name]
    return out


def _check(value: Any) -> None:
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > MAX_INT:
        raise ValueError(f"{value} is beyond 2**53: it is not a number of the wire")
    for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        _check(item)


def dumps(data: Any) -> bytes:
    """The canonical bytes of a plain value (dicts, lists, strings, numbers, booleans, ``None``): what a state and a
    command are written as. The same value gives the same bytes on any hash seed."""
    _check(data)
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(data: Any) -> str:
    """The SHA-256 of :func:`dumps`: the hash of a state."""
    return hashlib.sha256(dumps(data)).hexdigest()


def encode(symbol: BaseModel) -> bytes:
    """The canonical bytes of a command or an answer."""
    return dumps(symbol.model_dump(mode="json"))


@cache
def _adapter(role: str) -> TypeAdapter:
    return TypeAdapter(EgressSymbol if role == "command" else IngressSymbol)


def decode(data: bytes | str, role: str) -> BaseModel:
    """The command (``role="command"``) or answer (``"answer"``) written in ``data``; anything else is refused."""
    return _adapter(role).validate_json(data)
