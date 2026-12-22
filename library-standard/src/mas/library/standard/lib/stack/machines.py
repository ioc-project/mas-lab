#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The machine of the stack (``lifecycle.machine.yaml``) and E-STACK, which calls ``start_layers`` and
``stop_layers`` of the stack when the table asks. The group is served before the file is loaded."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.driver.executors.ctx_calls import CtxCalls, table
from mas.runtime.machines.groups import serve_group
from mas.runtime.machines.spec import load_file

serve_group("stack", "E-STACK")
LIFECYCLE = load_file(Path(__file__).with_name("lifecycle.machine.yaml"))
EXECUTOR = CtxCalls("E-STACK", "stack")
TABLE = table(EXECUTOR)
