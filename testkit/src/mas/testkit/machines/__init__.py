#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The Mealy machines of MAS Lab as data: specs the code is checked against and graphs are exported from.

``model`` is the format, ``export`` writes a table as JSON or a graph and compares a state graph with it. A
machine is in its own module, as ``MACHINE``; :func:`get` finds it by name.
"""

from __future__ import annotations

import importlib

from mas.testkit.machines.model import Machine

NAMES = (
    "activation",
    "checkpoint",
    "children",
    "dp_batch",
    "dp_batch_retry",
    "dp_scheduler",
    "host_flow",
    "timer_inbox",
    "wallet",
)


def get(name: str) -> Machine:
    if name not in NAMES:
        raise KeyError(f"no machine {name!r}; the kit has {', '.join(NAMES)}")
    return importlib.import_module(f"mas.testkit.machines.{name}").MACHINE
