#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The machine the SLIM plugin ships for the read health of a link (``link.machine.yaml``) and E-SLIM, which closes the
connection (``close_connection`` of the link) when the table asks. The group is served before the file is loaded."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.driver.executors.ctx_calls import CtxCalls, table
from mas.runtime.machines.groups import serve_group
from mas.runtime.machines.spec import load_file

serve_group("slim", "E-SLIM")
LINK = load_file(Path(__file__).with_name("link.machine.yaml"))
EXECUTOR = CtxCalls("E-SLIM", "slim")
TABLE = table(EXECUTOR)
