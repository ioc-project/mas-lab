#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The groups of commands, and the executor each is served by.

A table says *when* something is done (start a layer, send a reply, take a batch of an inbox host); the doing is code of
a plugin or of the host, which runs in the caller's loop or thread. So the effect a table asks for is an `outer`
effect, a command handed to the caller, and its executor is named by the group of its name (``host.take`` is served
by the executor of ``host``). The runtime serves one group, ``host``. A plugin that ships a table serves its own group
before it loads the file (:func:`serve_group`, one executor name per group, one group per executor name): loading the
file then registers the outer effects it declares in that group (:func:`declare_outer`), and a file that asks for a
group nobody serves is refused. The answers a command may give are the ones its table lists under ``answers:``; what
the table is told when the command returned or raised is declared in the file (``on_return``, ``on_raise``). This
module imports no I/O.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.machines.effects import REGISTRY, effect
from mas.runtime.machines.spec import Machine

#: Group of an effect name -> the executor that serves it. The runtime serves ``host`` (what an inbox host does for
#: ``host_serve``); a plugin adds its own with :func:`serve_group`.
EXECUTOR_OF_GROUP: dict[str, str] = {"host": "E-HOST"}

#: Group of an effect a policy table asks for -> what serves it: the services of the policy set (``machines/policy.py``)
#: run these in the step of the hook, they are not commands of the driver's loop.
SERVICE_OF_GROUP = {"journal": "the journal of the policy set"}


def serve_group(group: str, executor: str) -> None:
    """Say that the commands of ``group`` are served by the executor called ``executor``. A group and an executor name
    belong together: a second group under the same executor name, or the same group under another name, is an error
    (the catalog names the executor of every command, so two executors must not share a name)."""
    if group in SERVICE_OF_GROUP:
        raise ValueError(f"the group {group!r} is a service of the policy set")
    if (known := EXECUTOR_OF_GROUP.get(group)) is not None:
        if known != executor:
            raise ValueError(f"the group {group!r} is served by {known}, not {executor}")
        return
    if executor in EXECUTOR_OF_GROUP.values():
        raise ValueError(f"the executor name {executor} already serves another group")
    EXECUTOR_OF_GROUP[group] = executor


def commands(group: str) -> tuple[str, ...]:
    """The commands (``group.verb``) of one group that are registered so far, for the executor that serves it."""
    return tuple(sorted(n for n, e in REGISTRY.items() if e.outer and n.partition(".")[0] == group))


def _handed(_ctx: Any) -> None:
    raise RuntimeError("an outer effect is handed to the caller, never run by the interpreter")


def declare_outer(machine: Machine) -> None:
    """Register as an outer effect each command of ``machine`` whose group an executor serves and that nobody
    registered yet, with the answers the table lists. The loaders call it before the checks."""
    for _local, name, answers in machine.effects:
        if name.partition(".")[0] in EXECUTOR_OF_GROUP and name not in REGISTRY:
            effect(name, contract=f"{name}/v1", answers=answers, outer=True)(_handed)
