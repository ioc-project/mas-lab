#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Optional M_coord hook on kernel hot path (scoped via :mod:`runtime_context`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from mas.runtime.kernel.runtime_context import get_coordination

if TYPE_CHECKING:
    from mas.runtime.kernel.state import QProduct


class CoordHook(Protocol):
    def before_egress_governance(self, q: QProduct) -> None: ...
    def after_egress_allowed(self, q: QProduct) -> None: ...
    def on_egress_hitl(self, q: QProduct) -> None: ...
    def on_egress_blocked(self, q: QProduct) -> None: ...
    def on_gov_error(self, q: QProduct) -> None: ...
    def before_ingress_governance(self, q: QProduct) -> None: ...
    def after_ingress_allowed(self, q: QProduct) -> None: ...


def coord(hook: str, q: QProduct) -> None:
    """Tell the coordination bound to this feed, if any, that the kernel reached ``hook`` (a name of ``CoordHook``)."""
    notify = getattr(get_coordination(), hook, None)  # a hook a coordination does not have is not called
    if notify is not None:
        notify(q)
