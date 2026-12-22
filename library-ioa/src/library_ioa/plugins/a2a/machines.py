#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The machine the A2A plugin ships for the same-task handshake (``handshake.machine.yaml``) and E-A2A, which sends the
one reply (``send_reply`` of the channel) when the table asks. The group is served before the file is loaded."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.driver.executors.ctx_calls import CtxCalls, table
from mas.runtime.machines.groups import serve_group
from mas.runtime.machines.spec import load_file

serve_group("a2a", "E-A2A")
HANDSHAKE = load_file(Path(__file__).with_name("handshake.machine.yaml"))
EXECUTOR = CtxCalls("E-A2A", "a2a")
TABLE = table(EXECUTOR)
