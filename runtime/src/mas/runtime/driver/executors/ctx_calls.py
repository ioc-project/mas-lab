#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The executors of the commands a table asks for (``machines/groups.py``): the base a plugin builds its own on, and
the two the runtime serves, E-HOST (an inbox host, for ``host_serve``) and E-CLOCK (the wait of ``retry`` and ``slot``).

A command ``group.verb`` calls ``ctx.verb()`` of the object the caller binds as the ``ctx`` of the run (a coroutine
function is awaited by ``run``; ``run_sync`` refuses it). What the table is told afterwards is declared in its file by
command: ``on_return`` when the call returned, ``on_raise`` when it raised; the raise itself is a ``Fault`` of the loop,
kept and raised when the run is over (``tables.Driven``). A plugin serves its group, loads its machine files, then
builds the executor and its table::

    serve_group("peer", "E-PEER")
    TABLE_MACHINE = load_file(HERE / "link.machine.yaml")
    TABLE = table(CtxCalls("E-PEER", "peer"))

A command of the ``host`` group says what happened in the word it returns, one of the answers its table lists.
"""

from __future__ import annotations

import inspect
from typing import Any

from mas.runtime.driver.loop import Executor, NeedsLoop, serving
from mas.runtime.driver.tables import Feed, Said
from mas.runtime.driver.world import DriverTrace
from mas.runtime.machines import groups, spec


class CtxCalls(Executor):
    """Calls ``ctx.<verb>()`` for each command of ``group`` and tells the table it returned (the ``on_return`` of the
    command); one that raises is a ``Fault`` of the loop (its ``on_raise``). Build it after the files of the group were
    loaded: it serves the commands registered by then."""

    answers = (Said,)

    def __init__(self, name: str, group: str) -> None:
        if groups.EXECUTOR_OF_GROUP.get(group) != name:
            raise ValueError(f"{name} does not serve the group {group!r}: call serve_group first")
        self.name, self.group = name, group
        self.serves = tuple(f"Do.{c}" for c in groups.commands(group))

    @staticmethod
    def _said(world: Feed, command: Any, result: Any) -> list[Said]:
        name = world.returned.get(command.op)
        return [] if name is None else [Said(name)]

    def run_sync(self, world: Feed, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        said: list[Said] = []
        for command in commands:
            call = getattr(world.ctx, command.op.partition(".")[2])
            if inspect.iscoroutinefunction(call):
                raise NeedsLoop(f"{command.op} is a coroutine: drive it with the async loop")
            said += self._said(world, command, call())
        return said

    async def run(self, world: Feed, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        said: list[Said] = []
        for command in commands:
            result = getattr(world.ctx, command.op.partition(".")[2])()
            if inspect.isawaitable(result):
                result = await result
            said += self._said(world, command, result)
        return said


class Host(CtxCalls):
    """What an inbox host does for ``host_serve`` (take a batch, render it, run its turn, settle it); the word the host
    returns is the answer (``Said``), no word is none."""

    def __init__(self) -> None:
        super().__init__("E-HOST", "host")

    @staticmethod
    def _said(world: Feed, command: Any, result: Any) -> list[Said]:
        return [Said(result)] if isinstance(result, str) else []


class Wait(CtxCalls):
    """E-CLOCK for a table that waits (``retry`` says ``wait``, ``slot`` says ``sleep``): the caller's ``wait()`` does
    the waiting (it reads the clock through ``clock.sleep`` or ``clock.asleep``) and the table takes ``tick``."""

    def __init__(self) -> None:
        self.name, self.group, self.serves = "E-CLOCK", "clock", ("Do.clock.wait",)

    @staticmethod
    def _said(world: Feed, command: Any, result: Any) -> list[Said]:
        return [Said("tick")]


def table(*executors: Executor) -> dict[str, Executor]:
    """The kinds each of ``executors`` serves, each to its executor: what ``Driven`` takes for the machines whose
    commands they run."""
    return serving(executors, {kind for ex in executors for kind in ex.serves})


spec.load("host_serve")  # registers the commands of the host group, which E-HOST serves
HOST_TABLE = table(Host(), Wait())
