#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The routing state of a run: recorded with its snapshot, restored without a scan, and the workspace warm start."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore
from mas.library.standard.lib.object_store.memory import MemoryObjectStore
from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory
from mas.library.standard.plugins.routing.route_table import StandardRouteTable
from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.registry import route_state
from mas.runtime.registry.route_state import RouteState, RouteStateMismatch
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn


class ScriptedDiscovery:
    """A scanner whose answer is the next one of a script: discovery that changes between runs."""

    def __init__(self, *answers: list[str]) -> None:
        self.answers, self.calls = list(answers), 0

    async def __call__(self) -> list[str]:
        self.calls += 1
        return self.answers.pop(0)


def _state(scanner: Any, *, store: Any = None, priorities: dict[str, int] | None = None, log: Any = None) -> RouteState:
    directory = StandardProviderDirectory(store=store)
    directory.declare(
        [
            Listing("local", "tool", ("echo",), claim="local"),
            Listing("remote", "tool", ("*",), claim="discovered"),
        ],
        {"remote": scanner},
    )
    return RouteState(directory, StandardRouteTable(priorities), log=log)


def _provider_of(state: RouteState, name: str) -> str:
    return state.index.resolve("tool", name)[0].provider


async def _scan(state: RouteState) -> None:
    await state.directory.refresh()
    state.build()


def test_replay_follows_the_recorded_discovery_not_the_current_one() -> None:
    first = _state(ScriptedDiscovery(["echo", "sum"]))
    asyncio.run(_scan(first))
    store = MemoryObjectStore()
    record = first.announce(store)
    assert _provider_of(first, "echo") == "remote"  # discovered beats local

    # the next run discovers something else
    second = _state(ScriptedDiscovery(["sum"]))
    asyncio.run(_scan(second))
    assert _provider_of(second, "echo") == "local"
    assert second.record()["snapshot_key"] != record["snapshot_key"]

    # the replay must follow the first run, and ask nobody
    never = ScriptedDiscovery()
    replayed = _state(never)
    index = replayed.restore(record, store)
    assert never.calls == 0
    assert index.version == record["route_table_version"]
    assert _provider_of(replayed, "echo") == "remote"
    assert _provider_of(replayed, "sum") == "remote"


def test_a_simulated_engine_replays_the_recorded_route() -> None:
    """The simulated engine's script carries what the first run's route table chose; the replay reaches the same."""
    first = _state(ScriptedDiscovery(["echo"]))
    asyncio.run(_scan(first))
    store = MemoryObjectStore()
    record = first.announce(store)
    chosen = _provider_of(first, "echo")
    script = {
        1: EngineIoReturn(
            correlation_id=1, response_kind="MODEL_TEXT", next_step="TOOL_CALL", tool_name="echo", tool_arguments={}
        )
    }
    engine = SimulatedEngine(script=script)
    replayed = _state(ScriptedDiscovery())
    replayed.restore(record, store)
    returned = asyncio.run(engine.ainvoke(InvokeEngineIo(correlation_id=1, op="LLM_CALL")))
    assert _provider_of(replayed, returned.tool_name) == chosen == "remote"


def test_announce_publishes_one_event_and_keeps_the_blob() -> None:
    log = route_state.RoutingLog()
    state = _state(ScriptedDiscovery(["echo"]), log=log)
    asyncio.run(_scan(state))
    store = MemoryObjectStore()
    record = state.announce(store)
    assert state.announce(store) == record  # the same state twice is one entry
    (entry,) = log.states()
    assert entry.record == record
    assert store.get(record["snapshot_key"]) == entry.blob
    assert len(record["route_table_version"]) == 64


def test_a_table_with_other_priorities_refuses_the_replay() -> None:
    state = _state(ScriptedDiscovery(["echo"]))
    asyncio.run(_scan(state))
    store = MemoryObjectStore()
    record = state.announce(store)
    other = _state(ScriptedDiscovery(), priorities={"discovered": 1})
    with pytest.raises(RouteStateMismatch, match="priorities changed"):
        other.restore(record, store)


def test_a_missing_snapshot_is_a_mismatch_not_a_scan() -> None:
    never = ScriptedDiscovery()
    state = _state(never)
    with pytest.raises(RouteStateMismatch, match="not in the store"):
        state.restore({"snapshot_key": "0" * 64}, MemoryObjectStore())
    assert never.calls == 0


def test_the_workspace_cache_warm_starts_a_run_whose_provider_is_down(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    first = _state(ScriptedDiscovery(["echo", "sum"]), store=FilesystemObjectStore(cache))
    asyncio.run(first.directory.refresh())

    async def down() -> list[str]:
        raise ConnectionError("provider is down")

    second = _state(down, store=FilesystemObjectStore(cache))
    asyncio.run(_scan(second))  # the first scan of a new process: the cached names carry it
    assert _provider_of(second, "sum") == "remote"
    assert (cache / "refs").is_dir()
    assert any(p.suffix == ".blob" for p in cache.iterdir())


def test_the_cache_is_off_by_default_and_a_path_turns_it_on(tmp_path: Path) -> None:
    assert StandardProviderDirectory.from_spec({})._store is None
    on = StandardProviderDirectory.from_spec({"cache": str(tmp_path / "c")})
    assert isinstance(on._store, FilesystemObjectStore)
    assert on._store.directory == tmp_path / "c"
    explicit = StandardProviderDirectory.from_spec(
        {"cache": True, "store": {"type": "filesystem", "params": {"path": str(tmp_path / "s")}}}
    )
    assert explicit._store.directory == tmp_path / "s"  # store wins over cache


def test_cache_true_lands_in_the_workspace(tmp_path: Path) -> None:
    from mas.library.standard.lib.routing.cache import DEFAULT_CACHE_DIR, cache_path

    assert cache_path(True, base=tmp_path) == tmp_path / DEFAULT_CACHE_DIR
    assert cache_path("elsewhere", base=tmp_path) == tmp_path / "elsewhere"
    assert cache_path(False, base=tmp_path) is None
