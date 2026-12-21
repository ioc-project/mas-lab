from __future__ import annotations

import asyncio

import pytest
from mas.library.standard.lib.comm.send_routes import LAST_SEND_ROUTE
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.system_tools.send import SendTool
from mas.runtime.registry.agent_comm_routes import (
    AgentCommRoute,
    AgentRouteConflict,
    UnknownDelegationPeerError,
    build_agent_comm_routes,
)


class Link:
    USES = frozenset({"delegation.send_wait"})

    def __init__(self, answer: str = "", fail: BaseException | None = None) -> None:
        self.answer, self.fail, self.calls = answer, fail, 0

    async def asend(self, target_agent_id: str, task: str, **_: object) -> str:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.answer


def _local() -> LocalAgentComm:
    return LocalAgentComm(lambda *_: asyncio.sleep(0, "local"))


def _tool(primary: Link, second: Link, *, second_priority: int = 10) -> SendTool:
    routes = build_agent_comm_routes(
        ["ops"],
        _local(),
        {"ops": [AgentCommRoute("ops", "a2a", primary), AgentCommRoute("ops", "mcp", second, second_priority)]},
        delegated_names={"ops"},
    )
    return SendTool(comm=_local(), routes=routes, allowed_peers=["ops"])


def test_two_links_at_the_same_priority_are_a_conflict_with_the_old_words() -> None:
    with pytest.raises(AgentRouteConflict, match="agent 'ops' has two routes") as caught:
        build_agent_comm_routes(
            ["ops"],
            _local(),
            {"ops": [AgentCommRoute("ops", "a2a", Link()), AgentCommRoute("ops", "mcp", Link())]},
            delegated_names=set(),
        )
    assert isinstance(caught.value, UnknownDelegationPeerError)


def test_a_peer_with_one_link_has_no_alternates() -> None:
    routes = build_agent_comm_routes(
        ["ops"], _local(), {"ops": AgentCommRoute("ops", "a2a", Link())}, delegated_names=set()
    )
    assert routes["ops"].alternates == ()
    assert routes["ops"].index is None


async def test_a_refused_connection_falls_back_to_the_next_link_even_for_a_message_that_must_not_repeat() -> None:
    first, second = Link(fail=ConnectionRefusedError("Connection refused")), Link("from mcp")
    tool = _tool(first, second)

    assert await tool.asend("ops", "do it") == "from mcp"
    assert (first.calls, second.calls) == (1, 1)
    stamps = LAST_SEND_ROUTE.get()
    assert stamps[0]["route"] == "ops/mcp:ops"
    assert [s["status"] for s in stamps[1:]] == ["failed"]


async def test_a_send_that_left_never_runs_on_a_second_route() -> None:
    first, second = Link(fail=RuntimeError("peer reset the connection")), Link("from mcp")
    tool = _tool(first, second)

    text = await tool.asend("ops", "do it")

    assert text.startswith("[send] agent 'ops' failed")
    assert second.calls == 0


async def test_a_send_with_a_fixed_message_id_may_repeat_on_the_next_link() -> None:
    first, second = Link(fail=ConnectionResetError("Connection reset")), Link("from mcp")
    tool = _tool(first, second)

    assert await tool.asend("ops", "do it", message_id="m-1") == "from mcp"
    assert second.calls == 1


class Lister(Link):
    def __init__(self, ids: list[str] | None = None, *, fail: bool = False, answer: str = "") -> None:
        super().__init__(answer)
        self.ids, self.broken = ids or [], fail

    async def alist_agents(self) -> list[str]:
        if self.broken:
            raise ConnectionError("card unavailable")
        return self.ids


def _directory(**params: object):
    from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory

    return StandardProviderDirectory.from_spec(params)


async def test_a_startup_scan_gives_the_agents_a_link_serves_a_route_below_the_explicit_ones() -> None:
    from mas.library.standard.lib.comm.peer_directory import scan_peers

    remote = AgentCommRoute("remote", "a2a", Lister(["planner", "ops"], answer="from card"))
    found = await scan_peers(_directory(), {"a2a:hub": remote})

    routes = build_agent_comm_routes(
        ["ops"],
        _local(),
        {"ops": AgentCommRoute("ops", "mcp", Link("explicit"))},
        delegated_names={"planner", "ops"},
        discovered=found,
    )

    assert routes["planner"].kind == "a2a" and routes["planner"].alternates == ()
    assert routes["ops"].kind == "mcp"  # explicit first, the discovered link behind it
    assert [r.kind for r in routes["ops"].alternates] == ["a2a"]


async def test_a_link_that_cannot_list_stays_a_wildcard_and_adds_no_route() -> None:
    from mas.library.standard.lib.comm.peer_directory import scan_peers

    found = await scan_peers(_directory(), {"mcp:hub": AgentCommRoute("hub", "mcp", Link())})

    assert found["mcp:hub"][1] == ()


async def test_a_scan_that_fails_before_any_answer_is_a_discovery_failure() -> None:
    from mas.library.standard.lib.comm.peer_directory import scan_peers
    from mas.runtime.contracts.provider_directory import DiscoveryFailed

    with pytest.raises(DiscoveryFailed):
        await scan_peers(_directory(), {"a2a:hub": AgentCommRoute("hub", "a2a", Lister(fail=True))})


async def test_a_routed_send_stamps_the_tool_result_the_way_a_tool_route_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine's TOOL_RESULT of a send carries the route and the table version the journal result line reads."""
    from types import SimpleNamespace

    from mas.library.standard.plugins.engine.live import LiveLlmEngine
    from mas.runtime.driver.executors import tool as executors
    from mas.runtime.schema.egress import InvokeEngineIo

    send = _tool(Link(fail=ConnectionRefusedError("Connection refused")), Link("from mcp"))

    async def execute(tool: str, **_: object) -> str:
        return await send.asend("ops", "do it")

    monkeypatch.setattr(executors, "aexecute_engine_tool", execute)
    engine = SimpleNamespace(
        _in_flight=lambda: SimpleNamespace(name="send", payload={}),
        delegation=None, ctx=None, tool_provider=None, engine_tool_contracts=None, tool_placement=None,
        tool_timeout_s=None, enforce_tool_timeouts=False, media_store=None, use_tool_loop=True,
    )  # fmt: skip
    ret = await LiveLlmEngine._adispatch(engine, InvokeEngineIo(correlation_id=1, op="TOOL_CALL"))  # type: ignore[arg-type]

    route = next(s for s in ret.cache_events if s["layer"] == "route")
    assert route["route"] == "ops/mcp:ops" and route["version"]
    assert [s["layer"] for s in ret.cache_events].count("fallback") == 1


async def test_a_send_with_one_link_leaves_no_route_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from mas.library.standard.plugins.engine.live import LiveLlmEngine
    from mas.runtime.driver.executors import tool as executors
    from mas.runtime.schema.egress import InvokeEngineIo

    LAST_SEND_ROUTE.set(({"layer": "route", "route": "stale", "version": "v0"},))

    async def execute(tool: str, **_: object) -> str:
        return "ok"

    monkeypatch.setattr(executors, "aexecute_engine_tool", execute)
    engine = SimpleNamespace(
        _in_flight=lambda: SimpleNamespace(name="send", payload={}),
        delegation=None, ctx=None, tool_provider=None, engine_tool_contracts=None, tool_placement=None,
        tool_timeout_s=None, enforce_tool_timeouts=False, media_store=None, use_tool_loop=True,
    )  # fmt: skip
    ret = await LiveLlmEngine._adispatch(engine, InvokeEngineIo(correlation_id=1, op="TOOL_CALL"))  # type: ignore[arg-type]
    assert ret.cache_events == []
