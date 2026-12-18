#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The format of a machine spec, which lives in the runtime (``mas.runtime.machines.spec``).

The kit reads the same objects the runtime runs: there is one copy of each machine, the YAML spec in
``mas/runtime/machines/specs``. This module only gives the kit the names it uses.
"""

from __future__ import annotations

from mas.runtime.machines.spec import (
    Graph,
    Input,
    Machine,
    Move,
    Property,
    Rule,
    State,
    Var,
    check_properties,
    evaluate,
    load,
    load_file,
    parse,
)

__all__ = [
    "Graph",
    "Input",
    "Machine",
    "Move",
    "Property",
    "Rule",
    "State",
    "Var",
    "check_properties",
    "evaluate",
    "load",
    "load_file",
    "parse",
]
