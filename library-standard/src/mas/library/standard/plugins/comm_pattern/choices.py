#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Built-in communication patterns: all and round_robin."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar

from mas.library.standard.lib.comm_pattern import CommPattern, Selection


class All(CommPattern):
    """Every member: a broadcast. The default."""

    kind: ClassVar[str] = "all"
    fairness: ClassVar[str] = "fixed"  # the same selection at every send

    def choose(self, members: Sequence[str], key: str, state: Mapping[str, object], seed: int) -> Selection:
        return Selection(tuple(members))


class RoundRobin(CommPattern):
    """One member per send, in turn: the n-th send goes to member ``n mod size``."""

    kind: ClassVar[str] = "round_robin"
    fairness: ClassVar[str] = "rotating"  # every member is reached in turn

    def choose(self, members: Sequence[str], key: str, state: Mapping[str, object], seed: int) -> Selection:
        sent = state.get("sent", 0)
        return Selection((members[(sent if isinstance(sent, int) and sent > 0 else 0) % len(members)],))
