#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Send API entries: ``peers`` and ``groups``, ``name``, ``roster``, ``send_to``, the roster tool, subagents."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from mas.library.standard.plugins.engine_tools.subagent_spawner import SubagentSpawner
from mas.library.standard.plugins.send_api.builtin import DelegateTo, Roster, Send, SendTo
from mas.runtime.contracts.send_api import AddressView, Call, SendApiError, build_send_api

VIEW = AddressView(("b", "c", "d"), {"team": ("b", "c")}, {"b": "the b agent"})
MANIFEST = {"metadata": {"name": "a"}, "spec": {"communication": {"peers": [{"id": "b"}, {"id": "c"}]}}}


def test_a_selector_keeps_names_and_patterns_and_is_checked() -> None:
    api = Send({"peers": ["b"], "groups": ["te*"]})
    assert api.select(VIEW).addresses == ("b", "team")
    assert api.select(VIEW).descriptions == {"b": "the b agent"}
    assert api.resolve("send", {"to": "c", "message": "m"}) == "[send] 'c' is not an address this send API offers"
    assert api.resolve("send", {"to": "team", "message": "m"}) == Call("team", "m", "task")
    assert Send().select(VIEW) is VIEW
    for bad in ("b", 3):
        with pytest.raises(SendApiError, match="`peers`"):
            Send({"peers": bad})
    with pytest.raises(SendApiError, match="groups"):
        Send({"groups": 3})


def test_send_names_its_tool_and_can_leave_the_roster_out_of_the_description() -> None:
    [spec] = Send({"name": "tell", "roster": "tool"}).tools(VIEW, None)
    assert spec["name"] == "tell" and "list_addresses" in spec["description"]
    assert "enum" not in spec["parameters"]["properties"]["to"]
    [inline] = Send().tools(VIEW, None)
    assert inline["parameters"]["properties"]["to"]["enum"] == ["b", "c", "d", "team"]
    assert "b: the b agent" in inline["description"]
    assert Send({"peers": ["zzz"], "groups": []}).tools(VIEW, None) == []
    assert Send({"name": "tell"}).owns("tell") and not Send({"name": "tell"}).owns("send")
    with pytest.raises(SendApiError, match="roster"):
        Send({"roster": "maybe"})


def test_send_to_offers_one_tool_per_selected_address_with_a_fixed_intent() -> None:
    api = SendTo({"peers": ["b"], "groups": ["team"], "intent": "publish"})
    assert [t["name"] for t in api.tools(VIEW, None)] == ["send_to_b", "send_to_team"]
    assert "the b agent" in api.tools(VIEW, None)[0]["description"]
    assert api.owns("send_to_b") and not api.owns("send_to_") and not api.owns("send")
    assert api.resolve("send_to_team", {"message": "hi"}) == Call("team", "hi", "publish")
    assert "not an address" in api.resolve("send_to_c", {"message": "hi"})
    assert "string" in api.resolve("send_to_b", {"message": 3})
    with pytest.raises(SendApiError, match="intent"):
        SendTo({"intent": "shout"})


def test_the_roster_answers_from_the_view_and_sends_nothing() -> None:
    api = Roster({"peers": ["b", "d"], "groups": ["team"]})
    assert api.owns("list_addresses") and api.tools(VIEW, None)[0]["name"] == "list_addresses"
    assert api.answer("list_addresses", {}, VIEW).splitlines() == ["b: the b agent", "d", "team"]
    assert api.answer("list_addresses", {"match": "t*"}, VIEW) == "team"
    assert api.answer("list_addresses", {"match": "q*"}, VIEW) == "(no address)"
    assert api.resolve("list_addresses", {}).startswith("[send]")
    assert Send().answer("send", {}, VIEW) is None


def test_delegate_to_follows_the_selector_and_offers_peers_only_the_view_has() -> None:
    api = DelegateTo({"peers": ["b", "x*"]})
    assert "not an address" in api.resolve("delegate_to_c", {"task": "t"})
    assert api.resolve("delegate_to_b", {"task": "t"}) == Call("b", "t", "task")
    assert [t["name"] for t in api.tools(VIEW, MANIFEST)] == ["delegate_to_b"]
    live = AddressView(("b", "x1"), {}, {})
    assert [t["name"] for t in api.tools(live, MANIFEST)] == ["delegate_to_b", "delegate_to_x1"]


def test_two_send_entries_with_the_same_tool_name_are_refused() -> None:
    with pytest.raises(SendApiError, match="same tool name"):
        build_send_api({"communication": {"send_api": ["send", "send"]}})
    assert len(build_send_api({"communication": {"send_api": ["send", {"type": "send", "name": "tell"}, "$add"]}})) == 2


class _Context:
    def __init__(self) -> None:
        self.stopped: list[str] = []
        self.delivered: list[tuple[str, str, str]] = []
        self.materialized = SimpleNamespace(instances={})

    def observability_of(self, agent_id):
        return None

    def spawn_instance(self, manifest, *, template_id, manifest_dir=None, name=""):
        return f"p-{name}" if name else f"p.{template_id}.1"

    async def arun_turn(self, child, task, *, correlation_id=0, caller_call_id=""):
        if task == "boom":
            raise RuntimeError("boom")
        return f"{child}:{task}"

    def teardown_instance(self, child):
        self.stopped.append(child)

    def deliver(self, recipient, sender, text):
        self.delivered.append((recipient, sender, text))


def test_a_named_subagent_is_kept_until_stopped_and_a_failed_one_is_released() -> None:
    template = SimpleNamespace(manifest={}, path=SimpleNamespace(parent=None), description="Reviews")
    context = _Context()
    spawner = SubagentSpawner(parent_agent_id="p", session_id="s", templates={"w": template}, context=context)

    async def run() -> list[str]:
        return [
            await spawner.acall("create_subagent", {"template": "w", "task": "one"}),
            await spawner.acall("create_subagent", {"template": "w", "task": "two", "name": "rev"}),
            await spawner.acall("create_subagent", {"template": "w", "task": "again", "name": "rev"}),
            await spawner.acall("create_subagent", {"template": "w", "task": "x", "name": "bad name"}),
            await spawner.acall("create_subagent", {"template": "w", "task": "boom", "name": "oops"}),
            await spawner.acall("stop_subagent", {"id": "p.nope"}),
            await spawner.acall("stop_subagent", {"id": "p-rev"}),
        ]

    one, two, again, bad, boom, nope, stopped = asyncio.run(run())
    assert one == "p.w.1:one" and context.stopped[0] == "p.w.1"  # unnamed: torn down after its turn
    assert two.startswith("p-rev:two") and "kept" in two
    assert "exists" in again and "letters" in bad and "failed" in boom
    assert "p-oops" in context.stopped and "not a subagent you keep" in nope and "stopped" in stopped
    assert spawner.live_addresses() == {} and context.stopped[-1] == "p-rev"


def test_keep_needs_no_name_the_id_is_generated_returned_and_the_group_is_chosen() -> None:
    template = SimpleNamespace(manifest={}, path=SimpleNamespace(parent=None), description="Reviews")
    context = _Context()
    spawner = SubagentSpawner(
        parent_agent_id="p", session_id="s", templates={"w": template}, context=context, group="crew"
    )

    async def run() -> list[str]:
        return [
            await spawner.acall("create_subagent", {"template": "w", "task": "one", "keep": True}),
            await spawner.acall("create_subagent", {"template": "w", "task": "two", "name": "x", "group": "ops"}),
            await spawner.acall("create_subagent", {"template": "w", "task": "bad", "group": "no way"}),
        ]

    first, second, bad = asyncio.run(run())
    assert "p-w-1" in first and "group crew" in first  # generated id, stated in the result
    assert "group ops" in second and "letters" in bad
    assert spawner.live_groups() == {"crew": ("p-w-1",), "ops": ("p-x",)}
    assert context.stopped == []


def test_a_background_subagent_returns_at_once_and_its_answer_goes_to_the_parents_inbox() -> None:
    template = SimpleNamespace(manifest={}, path=SimpleNamespace(parent=None), description="Reviews")
    context = _Context()
    spawner = SubagentSpawner(parent_agent_id="p", session_id="s", templates={"w": template}, context=context)

    async def run() -> tuple[str, str]:
        started = await spawner.acall("create_subagent", {"template": "w", "task": "slow", "background": True})
        assert spawner.live_addresses() == {"p-w-1": "Reviews"}
        await asyncio.gather(*spawner._tasks.values())
        failing = await spawner.acall("create_subagent", {"template": "w", "task": "boom", "background": True})
        await asyncio.gather(*spawner._tasks.values())
        stopped = await spawner.acall(
            "create_subagent", {"template": "w", "task": "quiet", "name": "q", "background": True}
        )
        spawner.stop("p-q")
        await asyncio.sleep(0)
        return started + failing, stopped

    started, _ = asyncio.run(run())
    assert "background" in started
    assert ("p", "p-w-1", "p-w-1:slow") in context.delivered
    assert any("failed" in text for _, _, text in context.delivered)
    assert all(sender != "p-q" for _, sender, _ in context.delivered)


def test_the_roster_keeps_the_descriptions_it_was_listed_with() -> None:
    from mas.library.standard.plugins.system_tools.send import SendTool

    tool = SendTool(allowed_peers=["b", "c"], apis=[Roster({})])
    assert [
        t["function"]["name"]
        for t in tool.collect_openai_tools(MANIFEST, agent_id="a", peer_descriptions={"b": "the b agent"})
    ] == ["list_addresses"]
    # a call has no descriptions at hand: the ones given when the tools were listed answer
    assert tool._view(MANIFEST, "a").descriptions.get("b") == "the b agent"


def test_roster_none_shows_no_address_and_no_enum_but_still_sends() -> None:
    [spec] = Send({"roster": "none"}).tools(VIEW, None)
    assert "Addresses" not in spec["description"] and "b:" not in spec["description"]
    assert "enum" not in spec["parameters"]["properties"]["to"]


def test_peers_names_agents_that_are_not_peers() -> None:
    view = AddressView(("b", "c"), {"team": ("b", "c")}, {"b": "the b agent"}, others=("x", "y"))
    assert Send().select(view) is view  # the default: peers and declared groups, as before
    assert Send({"peers": ["x", "b"]}).select(view).peers == ("b", "x")
    assert Send({"peers": ["*"]}).select(view).peers == ("b", "c", "x", "y")
    assert Send({"peers": [], "groups": []}).select(view).addresses == ()


def test_a_group_a_count_or_shape_made_is_offered_only_when_asked() -> None:
    view = AddressView(("b", "c"), {"crew": ("b", "c")}, {}, generated={"worker": ("b", "c")})
    assert Send().select(view).addresses == ("b", "c", "crew")  # declared groups only, by default
    assert Send({"groups": "all"}).select(view).addresses == ("b", "c", "crew", "worker")
    assert Send({"groups": ["worker"]}).select(view).addresses == ("b", "c", "worker")
    assert Send({"peers": ["b"], "groups": []}).select(view).addresses == ("b",)
    with pytest.raises(SendApiError, match="groups"):
        Send({"groups": "some"})


def _hub(workers: int, **communication) -> dict:
    peers = [{"id": f"worker-{i}"} for i in range(1, workers + 1)]
    groups = {"worker": [f"worker-{i}" for i in range(1, workers + 1)]}
    return {
        "spec": {"communication": {"peers": peers, "groups": groups, "generated_groups": ["worker"], **communication}}
    }


def _offered(manifest: dict) -> tuple[list[dict], list]:
    from mas.runtime.contracts.send_api import neighbors

    apis = build_send_api(manifest["spec"])
    view = neighbors(manifest)
    return [tool for api in apis for tool in api.tools(view, manifest)], apis


def test_the_schema_default_is_the_value_the_code_uses() -> None:
    from pathlib import Path

    import yaml
    from mas.runtime.contracts.send_api import DEFAULT_ROSTER_INLINE_MAX

    schema = Path(__file__).resolve().parents[2] / "docs/schemas/runtime/agent.schema.yaml"
    communication = yaml.safe_load(schema.read_text(encoding="utf-8"))["properties"]["spec"]["properties"][
        "communication"
    ]
    assert communication["properties"]["roster_inline_max"]["default"] == DEFAULT_ROSTER_INLINE_MAX


def test_a_small_agent_keeps_one_delegate_tool_per_peer_and_an_inline_roster() -> None:
    tools, apis = _offered(_hub(3))
    assert [t["name"] for t in tools] == ["delegate_to_worker-1", "delegate_to_worker-2", "delegate_to_worker-3"]
    [send] = build_send_api(
        {**_hub(3)["spec"], "communication": {**_hub(3)["spec"]["communication"], "send_api": ["send"]}}
    )
    [tool] = send.tools(_view_of(_hub(3)), None)
    assert "worker-1" in tool["description"] and "enum" in tool["parameters"]["properties"]["to"]


def _view_of(manifest: dict) -> AddressView:
    from mas.runtime.contracts.send_api import neighbors

    return neighbors(manifest)


@pytest.mark.parametrize("workers", [1000, 5000])
def test_a_big_hub_offers_send_and_a_lookup_not_a_tool_or_a_name_per_worker(workers: int) -> None:
    import json

    manifest = _hub(workers)
    tools, apis = _offered(manifest)
    assert [t["name"] for t in tools] == ["send", "list_addresses"]
    assert len(json.dumps(tools)) < 5000  # the size of the model's tool list does not grow with the workers
    assert "worker-1;" not in tools[0]["description"] and "list_addresses" in tools[0]["description"]
    # a pattern still calls the delegate tool of any peer
    assert any(api.owns(f"delegate_to_worker-{workers}") for api in apis)
    roster = next(api for api in apis if api.kind == "roster")
    answer = roster.answer("list_addresses", {"match": "worker-99*"}, _view_of(manifest))
    assert answer is not None and "worker-99" in answer and "worker-1\n" not in answer


def test_the_threshold_is_in_the_spec_and_an_entry_can_decide_for_itself() -> None:
    assert [t["name"] for t in _offered(_hub(40))[0]] == ["send", "list_addresses"]
    assert len(_offered(_hub(40, roster_inline_max=100))[0]) == 40  # the spec raised the limit: a tool per peer
    big = _hub(40)
    big["spec"]["communication"]["send_api"] = [{"type": "send", "roster": "inline"}]
    [tool] = _offered(big)[0]
    assert "worker-40" in tool["description"]
    big["spec"]["communication"]["send_api"] = [
        {"type": "send"},
        "roster",
    ]  # auto, with a roster listed: not added twice
    assert [t["name"] for t in _offered(big)[0]] == ["send", "list_addresses"]
    big["spec"]["communication"]["send_api"] = ["delegate_to"]  # asked for by name: one tool per peer as before
    assert len(_offered(big)[0]) == 40


def test_delegate_to_listed_is_true_or_false() -> None:
    assert DelegateTo({"listed": False}).listed is False
    assert DelegateTo({}).listed is True
    with pytest.raises(SendApiError, match="listed is true or false"):
        DelegateTo({"listed": "no"})
