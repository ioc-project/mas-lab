#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""On-delegation plus a wake on queued messages matching a filter."""

from __future__ import annotations

from collections.abc import Sequence

from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.runtime.boundary.receive_api import AgentView, Envelope, InboxView
from mas.runtime.schema.egress import WAKE_UP_TEXT


class Hybrid(ReceiveBase):
    plugin_id = "hybrid"
    wakes_on_enqueue = True

    def __init__(self, *, channel: str = "", intent: str = "", field: str = "", **params: object) -> None:
        super().__init__(**params)
        self.channel = str(channel or "")
        self.intent = str(intent or "")
        self.field = str(field or "")

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del agent
        return any(self._match(item) for item in view.pending)

    def take(self, view: InboxView) -> Sequence[Envelope]:
        matched = tuple(item for item in view.pending if self._match(item))
        if not matched:
            return ()
        return super().take(InboxView(depth=len(matched), oldest_age_s=view.oldest_age_s, pending=matched))

    def _match(self, env: Envelope) -> bool:
        if env.sender == env.recipient and env.body == WAKE_UP_TEXT:
            return True  # the turn the agent's own pattern asked for: no filter holds it back
        if self.channel and env.channel != self.channel:
            return False
        if self.intent and env.intent != self.intent:
            return False
        if self.field and self.field not in env.fields:
            return False
        return True
