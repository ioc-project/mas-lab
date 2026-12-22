#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Default receive API: a delegation or user turn starts the pattern; queued mail waits."""

from __future__ import annotations

from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.runtime.contracts.receive_api import AgentView, Envelope, InboxView


class OnDelegation(ReceiveBase):
    plugin_id = "on-delegation"

    def waits(self, env: Envelope, *, busy: bool) -> bool:
        if env.intent in {"", "task", "ask"}:
            return True
        if env.intent == "inform":
            return not busy
        return False

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return False
