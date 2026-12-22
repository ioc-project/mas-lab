#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The turn end seam: the call a turn makes when it ended with no termination of its own. Types and the lookup.

A turn ends explicitly by a termination: a ``reply``, the answer of a delegation (it goes back to the caller), or a
``send`` with the end marker. When a turn finished with none, the receive loop asks the agent's ``turn_end`` plugin
``end(ctx)`` for the call to make: a tool of the agent's send APIs and its arguments (:class:`EndCall`), or ``None``
to send nothing. The loop makes that call through the send tool, as the model's own call goes, without offering it to
the model. The loop owns the facts (one termination per turn, ids, counters, checkpoint); the plugin only chooses.

Before a turn of a request starts, ``stop`` says whether the request has reached its bound. ``check`` refuses, in
one line, a setting that cannot run for the agent, given the address view of each agent (who it can reach).
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

from mas.runtime.contracts.send_api import AddressView

TURN_END_TYPE = "turn_end"
DEFAULT_TURN_END = "default"  # the plugin of a binding with no ``type``
FIELD = "spec.turn_end"

NO_SEND = "no_send"  # the turn ended regularly with no termination
ERROR = "error"  # the turn failed (the model call or a tool)


PASSED = "The turn ended with its send: it passed its token."  # its answer: a model loop stops at its termination

_PASSED: contextvars.ContextVar[Callable[[str], bool]] = contextvars.ContextVar(
    "mas_turn_passed", default=lambda agent: False
)


def turn_passed(agent: str) -> bool:
    """True when ``agent``'s current turn passed its token (its send that ends it): it is idle, and runs no more."""
    return _PASSED.get()(agent)


@contextmanager
def bound_turn_passed(passed: Callable[[str], bool]) -> Iterator[None]:
    """Bind, for a turn, the answer to :func:`turn_passed` (the receive loop owns the fact)."""
    token = _PASSED.set(passed)
    try:
        yield
    finally:
        _PASSED.reset(token)


class TurnEndError(ValueError):
    """A turn_end plugin or its parameters do not fit."""


@dataclass(frozen=True)
class TurnContext:
    """The facts of a turn that finished with no termination."""

    outcome: str = NO_SEND  # no_send or error
    sender: str = ""  # who sent the message that started the turn; "" for the user
    error: str = ""  # the failure, when the outcome is error


@dataclass(frozen=True)
class EndCall:
    """The call to make: ``name`` is a tool of the agent's send APIs (``send``, ``reply``, ...), ``args`` its
    arguments. The loop adds ``message`` (the turn's answer) unless ``args`` sets it."""

    name: str
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Stop:
    """A request that starts no more turns at this agent: ``reason`` is the event label. It is a failure of the
    agent, and goes the ``error`` path."""

    reason: str


class TurnEnd(Protocol):
    """A ``turn_end`` plugin."""

    def end(self, ctx: TurnContext) -> EndCall | None:
        """The call a turn with no termination makes, or ``None`` to send nothing. It must end the turn."""
        ...

    def stop(self, done: int, elapsed_s: float) -> Stop | None:
        """Whether a request that already ran ``done`` turns here, and reached this agent ``elapsed_s`` ago, stops."""
        ...

    def check(self, agent: str, reach: Mapping[str, AddressView], spec: Mapping[str, Any] | None) -> None:
        """Raise :class:`TurnEndError` (one line) when the plugin cannot run for ``agent``; ``reach[agent]`` is its
        view, ``spec`` its agent spec when known."""
        ...


def turn_end_binding(raw: Any) -> dict[str, Any]:
    """``spec.turn_end`` as ``{type, params?}``, ``type`` ``default`` when absent; ``{}`` when the key is absent."""
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding

    binding = normalize_plugin_binding(raw, field=FIELD)
    return {"type": DEFAULT_TURN_END, **binding} if binding else binding


def build_turn_end(raw: Any) -> TurnEnd:
    """The installed turn_end plugin ``raw`` names. Raises :class:`TurnEndError`."""
    from mas.runtime.registry import PluginUnavailable, get_registry

    binding = turn_end_binding(raw)
    info = get_registry().resolve_by_type(TURN_END_TYPE, str(binding.get("type") or ""))
    if info is None:
        raise TurnEndError(f"{binding.get('type')!r} is not an installed turn_end plugin")
    try:
        return info.load_class()(**dict(binding.get("params") or {}))
    except (PluginUnavailable, TypeError) as exc:
        raise TurnEndError(str(exc)) from exc
