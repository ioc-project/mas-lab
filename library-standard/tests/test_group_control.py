#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""reconcile: the declared groups against what a group control plane holds."""

from __future__ import annotations

from typing import Any

from mas.library.standard.lib.comm.group_control import reconcile


class _Fake:
    """A control plane with a moderator in every roster, and the calls it received."""

    def __init__(self, held: dict[str, set[str]] | None = None) -> None:
        self.held = {k: set(v) | {"mod"} for k, v in (held or {}).items()}
        self.calls: list[tuple[Any, ...]] = []

    def create_channel(self, name: str, members: list[str], options: dict[str, Any] | None = None) -> str:
        self.calls.append(("create", name, tuple(members)))
        self.held[name] = {*members, "mod"}
        return name

    def invite(self, channel: str, member: str) -> None:
        self.calls.append(("invite", channel, member))
        self.held[channel].add(member)

    def remove(self, channel: str, member: str) -> None:
        self.calls.append(("remove", channel, member))
        self.held[channel].discard(member)

    def close_channel(self, channel: str) -> None:
        self.calls.append(("close", channel))
        del self.held[channel]

    def members(self, channel: str) -> list[str]:
        return sorted(self.held[channel])

    def channels(self) -> list[str]:
        return sorted(self.held)


def test_missing_groups_are_created_and_a_second_run_changes_nothing() -> None:
    control = _Fake()
    done = reconcile(control, {"team": ["a", "b"]}, always=["mod"])
    assert done.created == ["team"] and done
    calls = list(control.calls)
    assert not reconcile(control, {"team": ["b", "a"]}, always=["mod"])
    assert control.calls == calls


def test_the_difference_is_invited_and_removed_and_the_always_member_stays() -> None:
    control = _Fake({"team": {"a", "b"}})
    done = reconcile(control, {"team": ["a", "c"]}, always=["mod"])
    assert done.invited == [("team", "c")] and done.removed == [("team", "b")]
    assert control.held["team"] == {"a", "c", "mod"}


def test_a_group_the_spec_dropped_is_closed_unless_pruning_is_off() -> None:
    control = _Fake({"old": {"a"}, "team": {"a"}})
    assert not reconcile(control, {"team": ["a"]}, always=["mod"], prune=False)
    assert reconcile(control, {"team": ["a"]}, always=["mod"]).closed == ["old"]
    assert list(control.held) == ["team"]


def test_a_resume_reconciles_from_the_spec_and_the_control_plane_alone() -> None:
    # The process restarted: nothing was kept but the spec. The control plane still holds the groups.
    control = _Fake({"team": {"a", "b"}})
    assert not reconcile(control, {"team": ["a", "b"]}, always=["mod"])
    control.held["team"].discard("b")  # a member lost while the process was down
    assert reconcile(control, {"team": ["a", "b"]}, always=["mod"]).invited == [("team", "b")]
