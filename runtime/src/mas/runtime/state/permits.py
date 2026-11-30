#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One-shot identity-tool permits. The kernel owns the map; the guard writes; the tool takes."""

from __future__ import annotations

from dataclasses import dataclass, field

from mas.runtime.state.fields import PluginState

PERMITS_MAP = "permits"
TTL_S = 300.0


@dataclass
class PermitRow:
    scope: str = ""
    agent: str = ""
    tool: str = ""
    call: str = ""
    issued_at: float = 0.0


@dataclass
class Permits(PluginState):
    """Permits the identity guard left for one call. Taken once; they lapse after TTL_S.

    Process-local on purpose: ``rows`` is not a ``state_field``, so no checkpoint carries it and a
    checkpoint file cannot forge one. A load grants nothing and an in-process backtrack leaves the
    rows as they are, so a spent permit stays spent.
    """

    rows: list[PermitRow] = field(default_factory=list)


# Process fallback for tests that grant or take with no session. A KernelConfig
# always declares its own Permits; restore of one session must not write this.
_LIVE = Permits()


def live_permits() -> Permits:
    return _LIVE


def store_of(registry: object | None) -> Permits:
    """The session permits map when *registry* has one, otherwise the process fallback."""
    from mas.runtime.state.registry import StateRegistry

    if isinstance(registry, StateRegistry) and registry.has(PERMITS_MAP):
        owned = registry.owned(PERMITS_MAP)
        if isinstance(owned, Permits):
            return owned
    return _LIVE


def ensure_permits(registry: object) -> Permits:
    """Declare the kernel permits map when a registry does not already have it."""
    from mas.runtime.state.registry import KERNEL_KIND, StateRegistry

    if not isinstance(registry, StateRegistry):
        raise TypeError("ensure_permits requires a StateRegistry")
    if not registry.has(PERMITS_MAP):
        registry.declare(PERMITS_MAP, Permits(), owner="kernel", kind=KERNEL_KIND)
    owned = registry.owned(PERMITS_MAP)
    if not isinstance(owned, Permits):
        raise TypeError("map 'permits' must be a Permits instance")
    return owned
