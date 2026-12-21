#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a design pattern is given and what it answers: values in, values out.

A pattern is the part of the loop that decides what comes next from the ledger. It implements
:meth:`DesignPatternPlugin.decide`, a function of a :class:`Turn` (its own data, the ledger, the config) that returns
the new data of the pattern and a :class:`Decision`. It never changes the product state, never calls the model, a tool
or the operator, and never sends a symbol: the kernel carries the decision out (governance, the ledger, the waits, the
telemetry), the same way for every pattern. A pattern that asks for something it did not declare (``USES``) is
refused where the kernel takes the decision, as it is for a symbol.

The data of a pattern is plain data (dicts, lists, numbers, strings): it is checkpointed, and a step that is not
committed leaves it as it was, because ``decide`` returns a new value instead of changing the old one.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mas.runtime.kernel.state import RunLedger
from mas.runtime.schema.egress import EmitClientResponse
from mas.runtime.schema.ingress import ToolCallSpec

if TYPE_CHECKING:
    from mas.runtime.kernel.config import KernelConfig


@dataclass(frozen=True, slots=True)
class Turn:
    """What the kernel shows a pattern: values only, none of which it may change.

    ``cause`` says why it is asked: ``context`` (the context of the turn is assembled: the pattern decides its first
    move) or ``return`` (an engine return was accepted into the ledger: it decides the next one). ``idle`` is true when
    the pattern was at rest before a steer (a steer from rest starts a turn).
    """

    data: Mapping[str, Any]  # the pattern's own state (``q.dp_data``)
    run: RunLedger  # the ledger, as a value: appending to it changes nothing the kernel keeps
    config: KernelConfig
    running_spec: dict | None = None
    cot_pass: int = 0  # the pass counter the kernel keeps for the turn (a fact it checkpoints)
    cause: str = "return"
    idle: bool = True


@dataclass(frozen=True, slots=True)
class Answer:
    """The turn is over: the client gets ``response``."""

    response: EmitClientResponse


# Every call carries ``binding``: the design-pattern binding of the agent spec the call is judged under, for a pattern
# that runs another one inside (the child's binding); ``None``: the agent's own.


@dataclass(frozen=True, slots=True)
class CallModel:
    """Ask the model. ``cot_pass``: set the pass counter to this value (the kernel keeps it)."""

    cot_pass: int | None = None
    binding: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class CallTool:
    """Call one tool. With no ``name``: the tool the model's reply asked for."""

    name: str | None = None
    arguments: Mapping[str, Any] | None = None
    binding: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class CallTools:
    """Call several tools as one batch. With no ``specs``: the calls of the model's reply."""

    specs: tuple[ToolCallSpec, ...] | None = None
    binding: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class CallMemory:
    """Ask the memory (a delegation, when the agent has a memory egress)."""

    binding: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class CallTransport:
    """Send a message to a peer (a delegation, when the agent has a transport egress)."""

    binding: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Wait:
    """Nothing to do yet: the turn stays where it is."""


@dataclass(frozen=True, slots=True)
class Quietly:
    """Carry out ``then`` without the telemetry event the pattern names in ``EVALUATED`` (what a branch of the pattern
    that is its own, not the reference schedule it extends, has always shown)."""

    then: Answer | CallModel | CallTool | CallTools | CallMemory | CallTransport


Decision = Answer | CallModel | CallTool | CallTools | CallMemory | CallTransport | Wait | Quietly
