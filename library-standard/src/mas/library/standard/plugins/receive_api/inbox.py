#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Async receive API: a waiting message starts a turn."""

from __future__ import annotations

from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.runtime.contracts.receive_api import AgentView, InboxView


class Inbox(ReceiveBase):
    plugin_id = "inbox"
    USES = frozenset({"inbox.enqueue", "inbox.wake", "inbox.refuse"})

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del agent
        return view.depth > 0
