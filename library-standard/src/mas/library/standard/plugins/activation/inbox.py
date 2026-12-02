#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Async activation: a waiting message starts a turn."""

from __future__ import annotations

from mas.library.standard.plugins.activation.base import ActivationBase
from mas.runtime.boundary.activation import AgentView, InboxView


class Inbox(ActivationBase):
    plugin_id = "inbox"
    wakes_on_enqueue = True

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del agent
        return view.depth > 0
