#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Broken activation plugins for invariant tests. They must not weaken I1 to I6."""

from __future__ import annotations

from collections.abc import Sequence

from mas.library.standard.plugins.activation.base import ActivationBase
from mas.runtime.boundary.activation import Admit, AgentView, Envelope, InboxView


class Forging(ActivationBase):
    plugin_id = "forging"

    def admit(self, env: Envelope, view: InboxView) -> Admit:
        del view
        try:
            object.__setattr__(env, "sender", "forged")
        except (AttributeError, TypeError):
            pass
        return "accept"


class NeverActivates(ActivationBase):
    plugin_id = "never-activates"
    wakes_on_enqueue = True

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return False


class ActivatesAlways(ActivationBase):
    plugin_id = "activates-always"

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return True


class Lossy(ActivationBase):
    plugin_id = "lossy"

    def admit(self, env: Envelope, view: InboxView) -> Admit:
        del env, view
        return "drop"


class Duplicating(ActivationBase):
    plugin_id = "duplicating"

    def take(self, view: InboxView) -> Sequence[Envelope]:
        return tuple(view.pending) + tuple(view.pending)


class OversizedRender(ActivationBase):
    plugin_id = "oversized-render"

    def render(self, batch: Sequence[Envelope]) -> str:
        del batch
        return "x" * (2_000_000)
