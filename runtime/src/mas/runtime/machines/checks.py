#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Checks made when machines are loaded, each a plain function that returns what is wrong (nothing: it is fine).

- `answer_problems`: every effect a table asks for is registered, and the answers it gives and the table takes are the
  same set; `raise_undeclared` raises `UndeclaredAnswer` (the error of the bus) for the first problem of that kind.
- `executor_problems`: every command a table asks for has an executor (or, for a policy table, a service of the policy
  set) that serves it (the group of its name).
- `coupling_problems`: the ports of a coupling match the machines, its loops are declared, and the commands of its
  machines are served.
- `import_problems`: a module of a machine imports no executor and no I/O module.

`verify` (a machine), `verify_coupling` (a coupling) and `verify_imports` (the modules of this package, once) are what
the loaders call: a machine, a coupling or a module that breaks a check is refused at load, with every problem named.
`test_machine_catalog_checks.py` holds every machine to them as well.
"""

from __future__ import annotations

import ast
import importlib.util
from collections.abc import Iterable, Mapping
from functools import cache

from mas.runtime.edge.bus import UndeclaredAnswer
from mas.runtime.machines import groups as served_groups
from mas.runtime.machines.coupling import Coupling
from mas.runtime.machines.effects import REGISTRY, Effect, problems
from mas.runtime.machines.spec import Machine

#: What a machine module may not import: the executors, and the modules that touch the world.
FORBIDDEN_IMPORTS = (
    "mas.runtime.driver.executors",
    "socket",
    "ssl",
    "http.client",
    "urllib.request",
    "requests",
    "httpx",
    "aiohttp",
    "websockets",
    "subprocess",
    "multiprocessing",
    "threading",
    "concurrent.futures",
    "time",
    "random",
    "secrets",
    "uuid",
    "tempfile",
    "shutil",
    "sqlite3",
    "asyncio",
)


#: The modules of this package that decide (the engine, the checkers, the catalog): the others hold the journal, the
#: carried state and the trace, which write or draw ids on purpose.
PURE_MODULES = ("spec", "effects", "coupling", "runner", "groups", "checks", "catalog", "wire")


def answer_problems(machine: Machine, registry: Mapping[str, Effect] | None = None) -> list[str]:
    """An effect nobody registered, an answer the table lists that the effect does not give, an answer the effect gives
    that the table has no input for."""
    return [f"{machine.name}: {p}" for p in problems(machine, dict(REGISTRY if registry is None else registry))]


def raise_undeclared(machine: Machine, registry: Mapping[str, Effect] | None = None) -> None:
    """:class:`UndeclaredAnswer` for the first answer an effect may give that the table does not declare."""
    for problem in answer_problems(machine, registry):
        if "has no input for" in problem or "never answers" in problem:
            raise UndeclaredAnswer(problem)


def executor_problems(machine: Machine, groups: Mapping[str, str] | None = None) -> list[str]:
    """A command (effect) whose group has no executor named."""
    served = {**served_groups.EXECUTOR_OF_GROUP, **served_groups.SERVICE_OF_GROUP} if groups is None else groups
    return [
        f"{machine.name}: {name} has no executor (group {name.partition('.')[0]!r})"
        for _local, name, _answers in machine.effects
        if name.partition(".")[0] not in served
    ]


def coupling_problems(coupling: Coupling, tables: Mapping[str, Machine] | None = None) -> list[str]:
    """The ports and loops of the coupling, the vocabulary of its machines, and the commands they ask for."""
    tables = dict(tables) if tables is not None else coupling.tables()
    out = [*coupling.problems(tables), *coupling.api_problems(tables)]
    for machine in tables.values():
        out += answer_problems(machine) + executor_problems(machine)
    return out


def import_problems(source: str, name: str = "module") -> list[str]:
    """The imports of `source` that a machine must not make."""
    bad: list[str] = []
    for node in ast.walk(ast.parse(source)):
        names: Iterable[str] = ()
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        for imported in names:
            if any(imported == f or imported.startswith(f + ".") for f in FORBIDDEN_IMPORTS):
                bad.append(f"{name}: imports {imported}")
    return sorted(set(bad))


class CheckFailed(ValueError):
    """A machine, a coupling or a module is refused at load: the message names every problem."""


def verify(machine: Machine, groups: Mapping[str, str] | None = None) -> Machine:
    """``machine`` when its effects and answers are consistent and every command has an executor; else an error.
    An answer the table has no input for is :class:`UndeclaredAnswer`, the error of the bus; anything else
    :class:`CheckFailed`. The import lint of the package is made once, with the first machine."""
    raise_undeclared(machine)
    verify_imports()
    if bad := answer_problems(machine) + executor_problems(machine, groups):
        raise CheckFailed(f"machine {machine.name} is refused at load: " + "; ".join(bad))
    return machine


def verify_coupling(coupling: Coupling) -> Coupling:
    """``coupling`` when its ports and loops are consistent and every command of its machines has an executor; else
    :class:`CheckFailed`. The check of the plugin APIs (``Coupling.api_problems``) needs the plugins wired, so it is
    left to :func:`coupling_problems`, which the catalog test runs on the host."""
    tables = coupling.tables()
    bad = coupling.problems(tables)
    for machine in tables.values():
        bad += answer_problems(machine) + executor_problems(machine)
    if bad:
        raise CheckFailed(f"coupling {coupling.name} is refused at load: " + "; ".join(bad))
    return coupling


@cache
def verify_imports() -> None:
    """Lint the deciding modules of this package once (``PURE_MODULES``): none imports an executor or a module that
    touches the world."""
    bad: list[str] = []
    for module in PURE_MODULES:
        name = f"{__package__}.{module}"
        loader = getattr(importlib.util.find_spec(name), "loader", None)
        source = loader.get_source(name) if hasattr(loader, "get_source") else None
        if source is None:  # a package without its sources (frozen): nothing to read
            return
        bad += import_problems(source, module)
    if bad:
        raise CheckFailed("machine modules are refused at load: " + "; ".join(bad))
