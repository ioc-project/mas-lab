#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Async receive API with a priority queue: a waiting message goes ahead of the ones that matter less."""

from __future__ import annotations

from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.runtime.contracts.receive_api import Envelope, InboxView


class Priority(Inbox):
    """Like ``inbox``, but a message that waits is placed by the integer in its ``field`` (default
    ``x.priority``; higher first, none counts as 0). Messages of equal priority keep their arrival order."""

    plugin_id = "priority"

    def __init__(self, *, field: str = "x.priority", **options: object) -> None:
        super().__init__(**options)
        self.field = str(field)

    def _rank(self, env: Envelope) -> int:
        try:
            return int(env.fields.get(self.field, 0))
        except (TypeError, ValueError):
            return 0

    def place(self, env: Envelope, view: InboxView) -> int:
        mine = self._rank(env)
        return sum(1 for waiting in view.pending if self._rank(waiting) >= mine)
