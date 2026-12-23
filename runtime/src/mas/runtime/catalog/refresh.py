#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""When to ask a source again. Clock is an argument; tests pass a fake now."""

from __future__ import annotations

from mas.runtime.catalog.types import RefreshPolicy

_MODES = frozenset({"always", "ttl", "never", "on-change"})


def should_refresh(
    policy: RefreshPolicy,
    *,
    now: float,
    cached_at: float | None,
    locked: bool,
) -> bool:
    """True when the caller should contact the source.

    A run that already has a lock never refreshes mid-run. ``never`` is the
    offline mode. ``ttl`` compares *cached_at* to *now*. ``on-change`` and
    ``always`` leave the cheap ``changed()`` call to the caller.
    """
    mode = policy.mode if policy.mode in _MODES else "ttl"
    if locked or mode == "never":
        return False
    if mode in {"always", "on-change"}:
        return True
    if cached_at is None:
        return True
    return (now - cached_at) >= max(int(policy.ttl_seconds), 0)
