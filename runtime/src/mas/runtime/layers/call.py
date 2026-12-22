#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The call a layer wraps, as one frozen value instead of one side channel per kind.

``InvokeEngineIo`` is the kernel wire and carries only ids and an op. What a layer needs about the call
(its target, its payload, whether it may repeat) used to travel in a context variable per kind. A
:class:`Call` carries it: the engine that dispatches a call announces one with :func:`announce`, and a layer
reads it with :func:`tool_call` / :func:`llm_payload`. A call announced inside another (a delegated child
engine running inside its parent's tool call) links to it through ``parent``, so a reader can tell its own
call from the one around it.
"""

from __future__ import annotations

import contextvars
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from mas.runtime.schema.ingress import EngineIoReturn

_NONE: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Call:
    """One call in flight: ``kind`` (llm|tool|send), the ``target`` key, the ``payload`` and its ``meta``."""

    kind: str
    payload: Any = None
    target: str = ""
    headers: Mapping[str, str] = _NONE
    meta: Mapping[str, Any] = _NONE
    parent: Call | None = field(default=None, repr=False)

    @property
    def name(self) -> str:
        """The tool name of a tool call."""
        return str(self.meta.get("name") or "")


@dataclass(frozen=True, slots=True)
class Reply:
    """The answer to a :class:`Call`: a view of ``EngineIoReturn`` (the kernel wire) that says whether it failed."""

    ret: EngineIoReturn

    @property
    def ok(self) -> bool:
        return not self.ret.failure_class and self.ret.response_kind != "ERROR"

    @property
    def text(self) -> str:
        return str(self.ret.text or "")

    @property
    def failure_class(self) -> str:
        return self.ret.failure_class


CALL: contextvars.ContextVar[Call | None] = contextvars.ContextVar("mas_call", default=None)


def announce(call: Call) -> contextvars.Token[Call | None]:
    """Make *call* the one in flight in this context, linked to the one it runs inside."""
    outer = CALL.get()
    if outer is not None:
        call = Call(call.kind, call.payload, call.target, call.headers, call.meta, outer)
    return CALL.set(call)


def tool_call_of(name: str, arguments: dict[str, Any], *, owner: int, cid: int) -> Call:
    from mas.runtime.contracts.delegation import parse_delegate_tool_name

    peer = parse_delegate_tool_name(name)
    target = f"peer:{peer}" if peer else f"tool:{name}"
    return Call("tool", arguments, target, meta=MappingProxyType({"name": name, "owner": owner, "call": cid}))


def send_call_of(
    peer: str,
    payload: Any,
    *,
    headers: Mapping[str, str] | None = None,
    idempotent: bool = False,
    deadline_s: float | None = None,
) -> Call:
    """A send to the agent *peer*: its envelope payload and wire headers. A send repeats only when ``idempotent``.

    The ``send`` kind is what a layer declared ``for: [send]`` wraps (retry, circuit breaker, timeout, impair). A
    send names no operation of its own, so the adapter that dispatches one announces this call and runs the pipeline
    with the op ``TRANSPORT_MSG``."""
    meta: dict[str, Any] = {"peer": peer, "idempotent": idempotent}
    if deadline_s is not None:
        meta["deadline_s"] = deadline_s
    return Call("send", payload, f"peer:{peer}", MappingProxyType(dict(headers or {})), MappingProxyType(meta))


def with_meta(call: Call, **meta: Any) -> Call:
    """*call* with *meta* added over its own, linked as it was (a call that goes on to another route)."""
    return Call(
        call.kind, call.payload, call.target, call.headers, MappingProxyType({**call.meta, **meta}), call.parent
    )


def route_meta() -> Mapping[str, Any] | None:
    """The meta a ``fallback`` layer above the call announced (``skip``, ``deadline_s``), or ``None`` without one.

    It is the nearest enclosing call of the same kind that carries it: a call announced under it (a cache layer that
    announces its own) still belongs to it, a call of another kind (a delegated engine inside a tool call) does not."""
    call = CALL.get()
    kind = call.kind if call is not None else ""
    while call is not None and call.kind == kind:
        if "skip" in call.meta:
            return call.meta
        call = call.parent
    return None


def skipped_routes() -> frozenset[str]:
    """The ids of the routes the call in flight has already tried (``meta["skip"]``), for the route stage to skip."""
    meta = route_meta()
    return frozenset(meta.get("skip") or ()) if meta is not None else frozenset()


def _innermost(kind: str) -> Call | None:
    call = CALL.get()
    while call is not None and call.kind != kind:
        call = call.parent
    return call


def tool_call() -> Call | None:
    """The innermost tool call in flight in this context, or ``None`` outside one."""
    return _innermost("tool")


def send_call() -> Call | None:
    """The innermost send in flight in this context, or ``None`` outside one."""
    return _innermost("send")


def llm_payload() -> dict[str, Any] | None:
    """The provider arguments of the leaf call in flight, or ``None`` outside one."""
    call = CALL.get()
    payload = call.payload if call is not None and call.kind == "llm" else None
    return payload if isinstance(payload, dict) else None
