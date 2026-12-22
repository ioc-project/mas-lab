#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tables of the provider side (retry, slot wait) and the small host that runs one: state is a value held here,
the step is the table's, the executors (``driver/executors/clock.py``) wait and read the clock."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from mas.runtime.machines.spec import Machine, load_file
from mas.runtime.spec.yaml_errors import safe_yaml_load

_HERE = Path(__file__).parent


@cache
def table(name: str) -> Machine:
    """The checked table ``<name>.machine.yaml`` of this package (one object, shared)."""
    return load_file(_HERE / f"{name}.machine.yaml")


@cache
def _waits() -> dict[str, dict[str, str]]:
    """The tables that ask for a wait, and the word each says it with (``waits.yaml``; E-CLOCK waits, the table takes
    ``tick``)."""
    return safe_yaml_load((_HERE / "waits.yaml").read_text(encoding="utf-8"), source="waits.yaml")


@cache
def _driven(name: str) -> Any:
    from mas.runtime.driver.executors import ctx_calls
    from mas.runtime.driver.tables import Driven

    return Driven(table(name), ctx_calls.HOST_TABLE, words=_waits()[name])


class Run:
    """One run of a table: ``fire(input)`` takes a step and gives its output; ``drive(input, ctx)`` and
    ``adrive`` take it through the loop, where the executor of a wait calls ``ctx.wait()`` and the table takes
    its ``tick``."""

    __slots__ = ("machine", "state", "_params")

    def __init__(self, name: str, **params: Any) -> None:
        self.machine = table(name)
        self.state = self.machine.initial()
        self._params = self.machine.params_for(**params) if params else None

    def fire(self, inp: str) -> str:
        self.state, out, _ = self.machine.run(self.state, inp, self._params)
        return out

    def drive(self, inp: str, ctx: Any) -> list[str]:
        """``fire`` through the loop: the output of every step the input caused (``wait``, then ``call``)."""
        self.state, outs, _ = _driven(self.machine.name).run(self.state, inp, ctx, self._params, keep=self._keep)
        return outs

    async def adrive(self, inp: str, ctx: Any) -> list[str]:
        self.state, outs, _ = await _driven(self.machine.name).arun(self.state, inp, ctx, self._params, keep=self._keep)
        return outs

    def _keep(self, state: Any) -> None:
        self.state = state


def step(name: str, value: Any, inp: str, *params: Any) -> tuple[Any, str]:
    """One step of a table whose state is one variable (the host keeps the rest), params in the order the table lists:
    ``(next value, output)``."""
    (nxt,), out, _ = table(name).run((value,), inp, params or None)
    return nxt, out
