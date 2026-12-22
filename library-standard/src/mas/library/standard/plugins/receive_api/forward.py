#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A dispatcher: pass what arrives to another agent, deterministically."""

from __future__ import annotations

from collections.abc import Sequence

from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.runtime.contracts.receive_api import AgentView, Decision, Envelope, InboxView


class Forward(ReceiveBase):
    """Forward every message (or only those with one of ``intents``) to the agent ``to``; the rest follow
    on-delegation. The caller of a task gets the answer of the agent it was passed to."""

    plugin_id = "forward"
    USES = frozenset()  # it passes on what arrives, declines nothing, and starts no turn of its own

    def __init__(self, *, to: str = "", intents: Sequence[str] = (), **options: object) -> None:
        super().__init__(**options)
        self.to = str(to).strip()
        if not self.to:
            raise ValueError("forward needs `to`: the agent that receives what arrives")
        self.intents = frozenset(str(i) for i in intents)

    def decide(self, env: Envelope, view: InboxView, agent: AgentView) -> Decision:
        if self.intents and (env.intent or "task") not in self.intents:
            return super().decide(env, view, agent)
        return Decision("forward", address=self.to)

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return False
