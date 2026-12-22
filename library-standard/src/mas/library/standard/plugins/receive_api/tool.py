#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model reads the inbox when it chooses; this plugin never starts a turn."""

from __future__ import annotations

from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.runtime.contracts.receive_api import AgentView, Envelope, InboxView


class Tool(ReceiveBase):
    plugin_id = "tool"
    when_busy_allowed = frozenset({"queue"})

    def waits(self, env: Envelope, *, busy: bool) -> bool:
        del env, busy
        return False

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return False
