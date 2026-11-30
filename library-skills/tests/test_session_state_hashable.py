#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A skill session state is one object per session: it can be a key, as it was before it became a state map."""

from __future__ import annotations

from mas.library.skills.lib.session import SkillSessionState


def test_a_session_state_is_hashable_and_compares_by_identity() -> None:
    """Kills: a dataclass ``__eq__`` that makes the tracker unhashable (it is a dict key and set member)."""
    first, second = SkillSessionState(), SkillSessionState()
    assert {first: 1, second: 2}[first] == 1
    assert first != second
    first.mark_activated("code-review")
    assert first == first and len({first, second}) == 2
