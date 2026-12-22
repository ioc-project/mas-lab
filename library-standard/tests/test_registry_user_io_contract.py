#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The registry user-io contract keeps its own copy of what it was sent."""

from __future__ import annotations

from mas.library.standard.lib.hitl.pending import HitlResolverRegistry
from mas.library.standard.plugins.hitl.contracts import RegistryUserIOContract


def test_a_delivered_update_is_a_deep_copy_of_what_was_sent() -> None:
    registry = HitlResolverRegistry()
    seen = []
    registry.subscribe_user_update(seen.append)
    involved, metadata = ["a"], {"k": ["v"], "n": 1}
    RegistryUserIOContract(registry).send_progress_update(
        message="m",
        session_id="s",
        agent_id="a",
        correlation_id=1,
        requesting_user_id="u",
        involved_agents=involved,
        metadata=metadata,
    )
    metadata["k"].append("late")
    involved.append("late")
    (update,) = seen
    assert dict(update.metadata) == {"k": ["v"], "n": 1}
    assert list(update.involved_agents) == ["a"]
