#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The group control plane, and the one function that brings it to what a spec declares.

A spec declares groups (``communication.groups``: a name and its members). A link that can hold them offers
the five calls below, plus ``channels`` to say which it holds now. :func:`reconcile` is the whole client: it reads
what the control plane reports and creates, invites, removes and closes the difference. It keeps no copy of any
roster, so it can run again at any time (a resume, a changed spec) and a second run changes nothing.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol


class GroupControl(Protocol):
    """Create, invite, remove, close and list the groups of one link or Channel Manager."""

    def create_channel(self, name: str, members: list[str], options: dict[str, Any] | None = None) -> str: ...

    def invite(self, channel: str, member: str) -> None: ...

    def remove(self, channel: str, member: str) -> None: ...

    def close_channel(self, channel: str) -> None: ...

    def members(self, channel: str) -> list[str]: ...

    def channels(self) -> list[str]: ...


@dataclass
class Reconciled:
    """What one :func:`reconcile` changed. All empty means the control plane already matched the spec."""

    created: list[str] = field(default_factory=list)
    invited: list[tuple[str, str]] = field(default_factory=list)
    removed: list[tuple[str, str]] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.created or self.invited or self.removed or self.closed)


def reconcile(
    control: GroupControl,
    desired: Mapping[str, Collection[str]],
    *,
    always: Collection[str] = (),
    prune: bool = True,
) -> Reconciled:
    """Make *control* hold exactly the *desired* groups (name to member ids).

    A missing group is created with its members; a group that exists gets the difference invited and removed;
    with *prune*, a group the control plane holds that the spec does not declare is closed. *always* names
    members the control plane keeps in every roster (the link's own agent, a moderator): they are never invited
    or removed for being absent from the spec.
    """
    kept = set(always)
    done = Reconciled()
    held = set(control.channels())
    for name, wanted in desired.items():
        want = set(wanted)
        if name not in held:
            control.create_channel(name, sorted(want))
            done.created.append(name)
            continue
        have = set(control.members(name))
        for member in sorted(want - have):
            control.invite(name, member)
            done.invited.append((name, member))
        for member in sorted(have - want - kept):
            control.remove(name, member)
            done.removed.append((name, member))
    if prune:
        for name in sorted(held - set(desired)):
            control.close_channel(name)
            done.closed.append(name)
    return done
