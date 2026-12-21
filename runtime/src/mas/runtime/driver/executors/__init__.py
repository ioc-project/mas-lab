#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The executors of the driver, each under a name (``docs/references/executors.md`` is written from this registry):
the calls of the engine by op (``E-MODEL``, ``E-TOOL``, ``E-MEM``, ``E-NET``), ``E-HUMAN``, ``E-CTX``, ``E-REPLY``;
``E-GOV`` and ``E-OBS`` observe each step; ``E-CLOCK`` (``clock.py``) is the only reader of time. Accounting is asked
through the kernel's bus, the journal and the checkpoint are written outside the driver. The commands of the tables
(an inbox host, retry, slot) are served by ``ctx_calls`` (E-HOST, E-CLOCK for a wait); a plugin builds its own on its
``CtxCalls``."""

from __future__ import annotations

from mas.runtime.driver.executors import ctx_calls
from mas.runtime.driver.executors.calls import Memory, Model, Net, Tool
from mas.runtime.driver.executors.context import Bind, Context, Transcript
from mas.runtime.driver.executors.edge import Human, Reply
from mas.runtime.driver.executors.gov import Gov
from mas.runtime.driver.executors.obs import Obs
from mas.runtime.driver.loop import serving

EXECUTORS = (Model(), Tool(), Memory(), Net(), Human(), Context(), Reply())
#: Before a step in this order, after it in this order: the context is bound, the governance is told, the log is
#: copied, the observers are told.
TAPS = (Bind(), Transcript(), Gov(), Obs())
TABLE = serving(EXECUTORS)

__all__ = ["EXECUTORS", "TABLE", "TAPS", "ctx_calls"]
