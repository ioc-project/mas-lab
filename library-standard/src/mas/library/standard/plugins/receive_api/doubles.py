#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Broken receive API plugins for invariant tests. They must not weaken I1 to I6."""

from __future__ import annotations

from collections.abc import Sequence

from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.runtime.contracts.receive_api import Admit, AgentView, Envelope, InboxView


class Forging(ReceiveBase):
    plugin_id = "forging"

    def admit(self, env: Envelope, view: InboxView) -> Admit:
        del view
        try:
            object.__setattr__(env, "sender", "forged")
        except (AttributeError, TypeError):
            pass
        return "accept"


class NeverActivates(ReceiveBase):
    plugin_id = "never-activates"
    USES = frozenset({"inbox.enqueue", "inbox.wake", "inbox.refuse"})

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return False


class ActivatesAlways(ReceiveBase):
    plugin_id = "activates-always"

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return True


class Lossy(ReceiveBase):
    plugin_id = "lossy"

    def admit(self, env: Envelope, view: InboxView) -> Admit:
        del env, view
        return "drop"


class Duplicating(ReceiveBase):
    plugin_id = "duplicating"

    def take(self, view: InboxView) -> Sequence[Envelope]:
        return tuple(view.pending) + tuple(view.pending)


class OversizedRender(ReceiveBase):
    plugin_id = "oversized-render"

    def render(self, batch: Sequence[Envelope]) -> str:
        del batch
        return "x" * (2_000_000)
