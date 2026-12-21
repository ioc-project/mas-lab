#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``communication.send_api`` is checked when a MAS is compiled, and picks the tools the model sees."""

from __future__ import annotations

from typing import Any

import pytest
from mas.ctl.manifest.mas_agent_merge import compile_agent_spec
from mas.library.standard.lib.llm.tool_definitions import openai_tools
from mas.library.standard.plugins.system_tools.send import SendTool

MAS = {
    "spec": {
        "agency": {"agents": [{"id": "a"}, {"id": "b"}, {"id": "c"}]},
        "workflow": {"entry": "a", "nodes": [{"id": "a", "delegates_to": ["b", "c"]}]},
    }
}


def _compile(apis: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = {"metadata": {"name": "a"}, "spec": {"communication": {"send_api": apis}}}
    compile_agent_spec(manifest, MAS["spec"]["workflow"], agent_id="a", mas=MAS)
    return manifest


def _offered(manifest: dict[str, Any]) -> list[str]:
    from mas.runtime.contracts.send_api import build_send_api

    tool = SendTool(allowed_peers=["b", "c"], apis=build_send_api(manifest["spec"]))
    return [t["function"]["name"] for t in openai_tools(manifest, agent_id="a", delegation=tool)]


def test_the_send_api_an_agent_names_decide_which_tools_it_is_offered() -> None:
    assert _offered(_compile(["send"])) == ["send"]
    assert _offered(_compile(["delegate_to"])) == ["delegate_to_b", "delegate_to_c"]
    assert _offered(_compile([])) == []


@pytest.mark.parametrize(
    ("apis", "message"),
    [(["nope"], "not an installed send_api"), ([{"type": "send", "intents": ["shout"]}], "intents"), ("send", "list")],
)
def test_a_send_api_that_does_not_fit_is_refused_at_compile_time(apis: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _compile(apis)


def _mas(**spec: Any) -> dict[str, Any]:
    base = {
        "agency": {"agents": [{"id": "a"}, {"id": "b"}, {"id": "c"}]},
        "workflow": {"entry": "a", "nodes": [{"id": "a", "delegates_to": ["b"], "peers": ["c"]}]},
    }
    return {"spec": {**base, **spec}}


def _written(mas: dict[str, Any], agent: dict[str, Any] | None = None, agent_id: str = "a") -> Any:
    manifest = agent or {"metadata": {"name": agent_id}, "spec": {}}
    compile_agent_spec(manifest, mas["spec"]["workflow"], agent_id=agent_id, mas=mas)
    return manifest["spec"]["communication"].get("send_api")


def test_the_mas_rows_go_to_the_agents_they_name_and_the_agent_list_replaces_them() -> None:
    mas = _mas(send_api=[{"type": "send", "agents": ["a"], "intents": ["task"]}, {"type": "roster"}])
    assert _written(mas) == [{"type": "send", "intents": ["task"]}, {"type": "roster"}]
    assert _written(mas, agent_id="b") == [{"type": "roster"}]
    own = {"metadata": {"name": "a"}, "spec": {"communication": {"send_api": ["delegate_to"]}}}
    assert _written(mas, own) == ["delegate_to"]


def test_add_keeps_the_mas_rows_at_its_position() -> None:
    mas = _mas(send_api=[{"type": "roster"}])
    own = {"metadata": {"name": "a"}, "spec": {"communication": {"send_api": ["delegate_to", "$add"]}}}
    assert _written(mas, own) == ["delegate_to", {"type": "roster"}]
    again = _written(mas, own)  # compile twice: a plain list comes out the same
    assert again == ["delegate_to", {"type": "roster"}]


def test_a_topology_defaults_to_send_and_keeps_delegate_to_for_delegation_links() -> None:
    assert _written(_mas(topology="full_mesh")) == ["send", "delegate_to"]
    assert _written(_mas(topology="full_mesh"), agent_id="b") == ["send"]
    assert _written(_mas()) is None  # no topology: the runtime default, delegate_to


def test_a_bad_mas_row_is_refused() -> None:
    with pytest.raises(ValueError, match="agents"):
        _written(_mas(send_api=[{"type": "send", "agents": []}]))
    with pytest.raises(ValueError, match="list"):
        _written(_mas(send_api="send"))
    with pytest.raises(ValueError, match="rows are"):
        _written(_mas(send_api=["send"]))


def _tools(apis: list[Any], peers: list[str] | None = None) -> list[str]:
    manifest = {
        "metadata": {"name": "a"},
        "spec": {
            "communication": {
                "peers": [{"id": p} for p in peers or ["b", "c", "d"]],
                "groups": {"team": ["b", "c"]},
                "send_api": apis,
            }
        },
    }
    from mas.runtime.contracts.send_api import build_send_api

    tool = SendTool(allowed_peers=peers or ["b", "c", "d"], apis=build_send_api(manifest["spec"]))
    return [t["name"] for t in tool.collect_tool_specs(manifest, agent_id="a")]


def test_peers_and_groups_restrict_an_entry_to_some_addresses() -> None:
    assert _tools([{"type": "send_to", "peers": ["b"], "groups": ["t*"]}]) == ["send_to_b", "send_to_team"]
    assert _tools([{"type": "send_to", "peers": ["b"], "groups": []}]) == ["send_to_b"]
    assert _tools([{"type": "send", "peers": [], "groups": ["team"]}]) == ["send"]
    assert _tools([{"type": "send", "peers": ["zzz"], "groups": []}]) == []
    with pytest.raises(ValueError, match="peers"):
        _compile([{"type": "send", "peers": "b"}])


def test_two_send_entries_need_two_names() -> None:
    assert _tools([{"type": "send", "name": "tell", "intents": ["publish"]}, "send"]) == ["tell", "send"]
    with pytest.raises(ValueError, match="same tool name"):
        _compile(["send", "send"])


def test_the_roster_lists_the_view_and_a_send_can_leave_it_out_of_its_description() -> None:
    import asyncio

    assert _tools(["roster", {"type": "send", "roster": "none"}]) == ["list_addresses", "send"]
    manifest = {
        "metadata": {"name": "a"},
        "spec": {"communication": {"peers": [{"id": "b"}, {"id": "c"}], "groups": {"team": ["b", "c"]}}},
    }
    from mas.runtime.contracts.send_api import build_send_api

    spec = {"communication": {"send_api": [{"type": "roster", "peers": ["b"], "groups": ["team"]}]}}
    tool = SendTool(allowed_peers=["b", "c"], apis=build_send_api(spec))
    out = asyncio.run(
        tool.acall_delegate_tool(
            "list_addresses", {"match": "*"}, ctx=type("C", (), {"manifest": manifest, "agent_id": "a"})()
        )
    )
    assert out.splitlines() == ["b", "team"]
    with pytest.raises(ValueError, match="roster"):
        _compile([{"type": "send", "roster": "sometimes"}])


def test_mas_receive_rows_go_to_the_agents_they_name_and_the_agent_wins() -> None:
    mas = _mas(receive_api=[{"type": "inbox", "agents": ["b"]}, {"type": "priority", "params": {"when_busy": "drop"}}])

    def received(agent_id: str, own: Any = None) -> Any:
        manifest = {"metadata": {"name": agent_id}, "spec": {"communication": {"receive_api": own} if own else {}}}
        compile_agent_spec(manifest, mas["spec"]["workflow"], agent_id=agent_id, mas=mas)
        return manifest["spec"]["communication"].get("receive_api")

    assert received("b") == {"type": "inbox"}  # the first row that names it
    assert received("a") == {"type": "priority", "params": {"when_busy": "drop"}}
    assert received("a", "hybrid") == "hybrid"  # its own wins
    for bad, message in ((["inbox"], "rows are"), ("inbox", "list"), ([{"type": "x", "agents": []}], "agents")):
        with pytest.raises(ValueError, match=message):
            compile_agent_spec(
                {"metadata": {"name": "a"}, "spec": {}},
                mas["spec"]["workflow"],
                agent_id="a",
                mas=_mas(receive_api=bad),
            )
