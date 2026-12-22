#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run folder records the routing it was announced under, and a replay restores it from the folder."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from mas.ctl.run_record import RunFolder, recording, restore_routing, routing_of
from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory
from mas.library.standard.plugins.routing.route_table import StandardRouteTable
from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.registry.route_state import RouteState, RouteStateMismatch


def _state(names: list[str]) -> RouteState:
    async def scan() -> list[str]:
        return names

    directory = StandardProviderDirectory()
    directory.declare([Listing("remote", "tool", ("*",), claim="discovered")], {"remote": scan})
    state = RouteState(directory, StandardRouteTable())
    asyncio.run(directory.refresh())
    state.build()
    return state


def test_the_result_carries_the_routing_and_the_snapshot_is_in_the_folder(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    with recording(folder):
        record = _state(["a", "b"]).announce()
    result = json.loads((tmp_path / "run" / "result.json").read_text())
    assert result["routing"] == {**record, "states": 1}
    assert routing_of(tmp_path / "run") == result["routing"]
    assert list((tmp_path / "run" / "routing").glob("*.blob"))


def test_a_replay_from_the_folder_follows_the_run_not_the_new_discovery(tmp_path: Path) -> None:
    with recording(RunFolder(tmp_path / "run")):
        _state(["a", "b"]).announce()
    fresh = _state(["z"])  # today's discovery
    assert fresh.index.names("tool") == ("z",)
    restore_routing(tmp_path / "run", fresh)
    assert fresh.index.names("tool") == ("a", "b")


def test_a_run_that_announced_nothing_writes_no_routing_field(tmp_path: Path) -> None:
    with recording(RunFolder(tmp_path / "run")):
        pass
    assert "routing" not in json.loads((tmp_path / "run" / "result.json").read_text())
    with pytest.raises(RouteStateMismatch, match="recorded no routing"):
        restore_routing(tmp_path / "run", _state(["a"]))
