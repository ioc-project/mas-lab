#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Send API: the tools the model gets for ``send``, built from the agent's address view."""

from __future__ import annotations

from typing import Any

import pytest
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.send_api.builtin import DelegateTo, Reply, Send
from mas.library.standard.plugins.system_tools.send import SendTool
from mas.runtime.contracts.send_api import (
    AddressView,
    Call,
    SendApiError,
    build_send_api,
    neighbors,
    parse_send_api,
)
from mas.runtime.registry.agent_comm_routes import AgentCommRoute


def _manifest(**spec: Any) -> dict[str, Any]:
    communication = {"peers": ["b", "c"], "groups": {"team": ["b", "c", "x"], "solo": ["x"]}}
    communication.update(spec.pop("communication", {}))
    return {"metadata": {"name": "a"}, "spec": {"communication": communication, **spec}}


def test_without_surfaces_the_agent_gets_delegate_to_unless_delegation_is_off() -> None:
    assert parse_send_api({}) == [("delegate_to", {})]
    assert parse_send_api({"behavior": {"delegation_style": "none"}}) == []


def test_surfaces_are_names_or_typed_rows() -> None:
    spec = {"communication": {"send_api": ["delegate_to", {"type": "send", "intents": ["task"]}]}}
    assert parse_send_api(spec) == [("delegate_to", {}), ("send", {"intents": ["task"]})]
    assert [type(s) for s in build_send_api(spec)] == [DelegateTo, Send]


@pytest.mark.parametrize("bad", ["send", [3], [{"intents": []}], [""], [{"type": ""}]])
def test_a_malformed_surface_list_is_refused(bad: object) -> None:
    with pytest.raises(SendApiError):
        parse_send_api({"communication": {"send_api": bad}})


def test_an_unknown_surface_and_a_parameter_it_does_not_read_are_refused() -> None:
    with pytest.raises(SendApiError, match="not an installed send_api"):
        build_send_api({"communication": {"send_api": ["nope"]}})
    with pytest.raises(SendApiError, match="unknown parameter"):
        build_send_api({"communication": {"send_api": [{"type": "delegate_to", "x": 1}]}})
    with pytest.raises(SendApiError, match="intents"):
        build_send_api({"communication": {"send_api": [{"type": "send", "intents": ["shout"]}]}})


def test_the_view_holds_available_peers_and_the_groups_made_of_peers() -> None:
    manifest = _manifest(communication={"peers": ["b", "c", {"id": "d", "enabled": False}]})
    view = neighbors(manifest, agent_id="a", descriptions={"b": "the b agent"})
    assert view.peers == ("b", "c")  # d is declared but taken away
    assert dict(view.groups) == {"team": ("b", "c")}  # x is no peer; a group left with no peer is dropped
    assert view.addresses == ("b", "c", "team")
    assert view.descriptions == {"b": "the b agent"}


def test_send_offers_one_tool_whose_address_is_any_peer_or_group() -> None:
    view = neighbors(_manifest(), agent_id="a", descriptions={"b": "numbers"})
    (tool,) = Send({}).tools(view, _manifest())
    props = tool["parameters"]["properties"]
    assert tool["name"] == "send" and props["to"]["enum"] == ["b", "c", "team"]
    assert props["intent"]["enum"] == ["task", "inform", "publish"]
    assert "b: numbers" in tool["description"]
    assert tool["semantics"]["subject_arg"] == "to"
    assert Send({}).tools(AddressView(), None) == []  # nobody to address, no tool


def test_send_resolves_a_call_and_refuses_what_it_does_not_offer() -> None:
    send = Send({"intents": ["task", "publish"]})
    assert send.resolve("send", {"to": "team", "message": " hi "}) == Call("team", "hi", "task")
    assert send.resolve("send", {"to": "b", "message": "x", "intent": "PUBLISH"}) == Call("b", "x", "publish")
    assert "not offered" in str(send.resolve("send", {"to": "b", "message": "x", "intent": "inform"}))
    assert "must be a string" in str(send.resolve("send", {"to": "b", "message": 3}))
    assert send.owns("send") and not send.owns("delegate_to_b")


def test_delegate_to_is_one_tool_per_peer_and_the_intent_is_a_task() -> None:
    manifest = _manifest()
    view = neighbors(manifest, agent_id="a")
    assert [t["name"] for t in DelegateTo({}).tools(view, manifest)] == ["delegate_to_b", "delegate_to_c"]
    api = DelegateTo({})
    assert api.resolve("delegate_to_b", {"task": " go "}) == Call("b", "go", "task")
    assert "not allowed" in str(api.resolve("delegate_to_b", {"task": "x", "intent": "publish"}))
    assert "must be a string" in str(api.resolve("delegate_to_b", {"task": 1}))
    assert api.owns("delegate_to_b") and not api.owns("send")


def _run(agent: str, task: str, *_: object) -> str:
    return f"ok:{agent}:{task}"


def test_the_send_tool_lists_what_its_surfaces_offer() -> None:
    manifest = _manifest()
    both = SendTool(
        allowed_peers=["b", "c"], apis=build_send_api({"communication": {"send_api": ["delegate_to", "send"]}})
    )
    assert [t["function"]["name"] for t in both.collect_openai_tools(manifest, agent_id="a")] == [
        "delegate_to_b",
        "delegate_to_c",
        "send",
    ]
    only_send = SendTool(allowed_peers=["b", "c"], apis=[Send({})])
    assert [t["function"]["name"] for t in only_send.collect_openai_tools(manifest, agent_id="a")] == ["send"]
    assert only_send.offers("send") and not only_send.offers("delegate_to_b")
    assert SendTool(allowed_peers=["b"]).offers("delegate_to_b")  # no api wired: the default one
    hidden = SendTool(allowed_peers=["b"], apis=[])  # delegation_style none: the model gets no tool ...
    assert hidden.collect_openai_tools(manifest, agent_id="a") == []
    assert hidden.claims("delegate_to_b")  # ... and a pattern still calls the peer


async def test_a_call_of_the_send_tool_delivers_to_the_address_it_names() -> None:
    tool = SendTool(comm=LocalAgentComm(_run), allowed_peers=["b"], apis=[Send({})])
    assert await tool.acall_delegate_tool("send", {"to": "b", "message": "hi"}) == "ok:b:hi"
    assert await tool.acall_delegate_tool("send", {"to": "b", "message": "hi", "intent": "publish"}) == "delivered"
    assert "not offered" in await tool.acall_delegate_tool("send", {"to": "b", "message": "hi", "intent": "steer"})


async def test_an_address_outside_the_view_is_refused_whatever_the_model_writes() -> None:
    tool = SendTool(comm=LocalAgentComm(_run), allowed_peers=["b"], apis=[Send({})])
    assert "not an address" in await tool.acall_delegate_tool("send", {"to": "zed", "message": "hi"})

    class _Ctx:
        agent_id = "a"
        manifest = _manifest()
        agent_comm = None

    assert await tool.acall_delegate_tool("send", {"to": "b", "message": "hi"}, ctx=_Ctx()) == "ok:b:hi"
    assert "not an address" in await tool.acall_delegate_tool("send", {"to": "zed", "message": "hi"}, ctx=_Ctx())


def test_the_default_receive_follows_the_intent_of_a_publish() -> None:
    """A published message is queued for the agent; no turn runs for it."""
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.message import message_envelope
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), server=True)
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    env, _ = message_envelope(sender="a", recipient="b", body="news", session="s1", intent="publish")
    host.put(env)
    assert ran == [] and [i.envelope.body for i in host.mailbox.queue.pending("s1", agent_id="b")] == ["news"]


async def test_a_group_task_reports_each_member_as_a_reply_a_drop_a_decline_a_failure_or_no_answer() -> None:
    import asyncio

    from mas.library.standard.lib.comm.group_send import GroupSend
    from mas.runtime.contracts.agent_comm import Declined

    async def send_one(member: str) -> str:
        if member == "c":
            raise RuntimeError("down")
        if member == "d":
            raise Declined("desk is closed")
        if member == "e":
            await asyncio.sleep(5)
        return "dropped" if member == "b" else f"done by {member}"

    spec = {"communication": {"address": {"team": {"kind": "all", "deadline_s": 0.05}}}}
    out = await GroupSend().send("team", ["a", "b", "c", "d", "e"], spec, send_one, key="k")
    assert out.splitlines() == [
        "[a] done by a",
        "[b] dropped",
        "[c] [send] failed: down",
        "[d] [send] declined: desk is closed",
        "[e] [send] no answer within 0.05s",
    ]
    assert "no available member" in await GroupSend().send("team", [], {}, send_one, key="k")
    bad = {"communication": {"address": {"team": {"kind": "all", "deadline_s": -1}}}}
    assert "deadline_s" in await GroupSend().send("team", ["a"], bad, send_one, key="k")


async def test_a_busy_peer_keeps_its_old_error_text() -> None:
    from mas.runtime.contracts.agent_comm import PeerBusy

    def _busy(*_a: Any, **_k: Any) -> str:
        raise PeerBusy("b")

    tool = SendTool(comm=LocalAgentComm(_busy), allowed_peers=["b"])
    out = await tool.acall_delegate_tool("delegate_to_b", {"task": "hi"})
    assert out.endswith("failed: peer 'b' is busy"), out


async def test_reply_to_an_agent_outside_the_view_is_the_run_user_not_user_colon_agent() -> None:
    from mas.runtime.contracts.agent_comm import bound_inbound

    answers: list[tuple[str, str]] = []
    comm = LocalAgentComm(_run)
    tool = SendTool(
        comm=comm,
        routes={"c": AgentCommRoute("c", "local", comm)},
        allowed_peers=["b"],
        apis=[Reply({})],
    )
    tool.answers = lambda to, sender, text, **_: answers.append((to, text))
    with bound_inbound(sender="c", intent="publish"):
        out = await tool.acall_delegate_tool("reply", {"message": "back"})
    assert out == "delivered"
    assert answers == [("user", "back")]


async def test_a_send_to_the_user_that_tells_of_a_failed_turn_is_marked_failed() -> None:
    from mas.library.standard.lib.comm.turn_end import BOUND_HEADER, FAILURE_CLASS_HEADER, TURN_ERROR_HEADER

    said: list[tuple[str, bool]] = []
    classes: list[str] = []
    comm = LocalAgentComm(lambda *_a, **_k: "ok")
    tool = SendTool(comm=comm, routes={}, allowed_peers=[], apis=[Send({})])
    tool.answers = lambda to, sender, text, failed=False, failure_class="": (
        said.append((text, failed)),
        classes.append(failure_class),
    )
    await tool.acall_delegate_tool("send", {"to": "user", "message": "fine"})
    await tool.acall_delegate_tool("send", {"to": "user", "message": "a failed"}, headers={TURN_ERROR_HEADER: "a"})
    bound = {TURN_ERROR_HEADER: "a", BOUND_HEADER: "a"}  # a ring that reached its bound ends: it did not fail
    await tool.acall_delegate_tool("send", {"to": "user", "message": "a at its bound"}, headers=bound)
    assert said == [("fine", False), ("a failed", True), ("a at its bound", False)]
    await tool.acall_delegate_tool(
        "send", {"to": "user", "message": "fatal"}, headers={TURN_ERROR_HEADER: "a", FAILURE_CLASS_HEADER: "fatal"}
    )
    assert classes[-1] == "fatal" and classes[:3] == ["", "", ""]  # the class the turn's error had reaches the mailbox


async def test_reply_with_to_user_answers_the_run_user_even_when_a_peer_started_the_turn() -> None:
    from mas.runtime.contracts.agent_comm import bound_inbound

    answers: list[tuple[str, str]] = []
    sent: list[tuple[str, str]] = []

    def run(target: str, text: str, *_a: Any, **_k: Any) -> str:
        sent.append((target, text))
        return "ok"

    comm = LocalAgentComm(run)
    tool = SendTool(
        comm=comm, routes={"b": AgentCommRoute("b", "local", comm)}, allowed_peers=["b"], apis=[Reply({"to": ["user"]})]
    )
    tool.answers = lambda to, sender, text, **_: answers.append((to, text))
    with bound_inbound(sender="b", intent="publish"):
        assert await tool.acall_delegate_tool("reply", {"message": "final"}) == "delivered"
    assert answers == [("user", "final")] and sent == []
    with pytest.raises(SendApiError, match="answer the run's user"):
        Reply({"to": ["b"]})


async def test_a_to_that_names_a_non_peer_lets_a_send_reach_it() -> None:
    comm = LocalAgentComm(_run)

    def tool(*apis: Any) -> SendTool:
        routes = {name: AgentCommRoute(name, "local", comm) for name in ("b", "z")}
        return SendTool(comm=comm, allowed_peers=["b"], apis=list(apis), routes=routes)

    class _Ctx:
        agent_id = "a"
        manifest = _manifest(communication={"peers": ["b"]})
        agent_comm = None

    refused = await tool(Send({})).acall_delegate_tool("send", {"to": "z", "message": "hi"}, ctx=_Ctx())
    assert "not an address this agent can send to" in refused  # no `peers`: the topology's peers and groups only
    named = tool(Send({"peers": ["b", "z"]}))
    assert await named.acall_delegate_tool("send", {"to": "z", "message": "hi"}, ctx=_Ctx()) == "ok:z:hi"
    spec = named.collect_openai_tools(_Ctx.manifest, agent_id="a")[0]["function"]
    assert spec["parameters"]["properties"]["to"]["enum"] == ["b", "z", "team"]  # and the declared group


def test_reply_always_ends_the_turn() -> None:
    assert Reply({}).resolve("reply", {"message": "done"}).ends is True
    with pytest.raises(SendApiError):
        Reply({"ends_turn": False})


def test_marker_mode_passes_the_token_only_with_end() -> None:
    api = Send({"mode": "marker"})
    assert api.resolve("send", {"to": "b", "message": "m", "intent": "inform"}).ends is False
    call = api.resolve("send", {"to": "b", "message": "", "intent": "inform", "end": True})
    assert call.ends is True and call.message == ""
    assert api.resolve("send", {"message": "m", "end": "yes"}) == "[send] end is true or false"
    assert "task waits" in api.resolve("send", {"to": "b", "message": "m", "intent": "task", "end": True})
    (tool,) = api.tools(AddressView(peers=("b", "c")), {"spec": {"turn_end": {}}})
    assert "end" in tool["parameters"]["properties"]


@pytest.mark.parametrize("mode", ["marker", "pass"])
def test_the_send_tool_of_an_agent_with_no_turn_end_is_as_before(mode: str) -> None:
    for peers in (("b",), ("b", "c")):
        (tool,) = Send({"mode": mode}).tools(AddressView(peers=peers), {"spec": {}})
        assert tool["description"].startswith(
            "Send a message to a peer or to a group (with one address, `to` is optional). intent 'task' hands over "
            "work and returns the answer, 'inform' and 'publish' deliver without waiting for work. Addresses: "
        )
        assert set(tool["parameters"]["properties"]) == {"to", "message", "intent"}
        assert tool["parameters"]["required"] == (["message"] if len(peers) == 1 else ["to", "message"])
    (one,) = Send({}).tools(AddressView(peers=("b",)), {"spec": {"turn_end": {}}})
    assert one["parameters"]["required"] == [] and "end true" in one["description"]


def test_pass_mode_makes_every_send_pass_the_token_and_the_model_sets_nothing() -> None:
    api = Send({"mode": "pass"})
    assert api.resolve("send", {"to": "b", "message": "m", "intent": "inform"}).ends is True
    assert api.resolve("send", {"to": "b", "message": "m", "intent": "publish", "end": False}).ends is True
    assert api.resolve("send", {"to": "b", "message": "m", "intent": "task"}).ends is False  # a delegation waits
    (tool,) = api.tools(AddressView(peers=("b", "c")), {"spec": {"turn_end": {}}})
    assert "end" not in tool["parameters"]["properties"] and "pass the token" in tool["description"]
    assert Send({}).mode == "marker"
    with pytest.raises(SendApiError, match="mode"):
        Send({"mode": "always"})


async def test_a_turn_has_one_termination_and_sends_nothing_after_it() -> None:
    from types import SimpleNamespace

    from mas.library.standard.lib.comm.turn_end import _TURN, TurnLog

    comm = LocalAgentComm(_run)
    tool = SendTool(
        comm=comm,
        routes={"b": AgentCommRoute("b", "local", comm)},
        allowed_peers=["b"],
        apis=[Reply({"to": ["user"]}), Send({"peers": ["b"]})],
    )
    told: list[str] = []
    tool.answers = lambda to, sender, text, **_: told.append(text)
    ctx = SimpleNamespace(agent_id="a", manifest=None)
    log = TurnLog("a", tid="turn-1")
    token = _TURN.set(log)
    try:
        assert "[send]" not in await tool.acall_delegate_tool("send", {"to": "b", "message": "half way"}, ctx=ctx)
        assert log.sent == []  # informs: not a termination
        assert await tool.acall_delegate_tool("reply", {"message": "done"}, ctx=ctx) == "delivered"
        assert log.sent == [("user", "publish", "turn-1")]
        for name in ("reply", "send"):  # a second termination, or any send after it, is refused
            args = {"to": "b", "message": "again"} if name == "send" else {"message": "again"}
            assert "already ended" in await tool.acall_delegate_tool(name, args, ctx=ctx)
        assert told == ["done"]
        log.replay.append(("user", "publish", "turn-1"))  # a resumed turn makes the termination a checkpoint saw
        assert await tool.acall_delegate_tool("reply", {"message": "done"}, ctx=ctx) == "delivered"
        assert told == ["done"] and log.replay == []
        delegated = TurnLog("a", tid="turn-2", delegated=True)
        _TURN.set(delegated)
        assert "answers the agent that delegated it" in await tool.acall_delegate_tool(
            "reply", {"message": "x"}, ctx=ctx
        )
    finally:
        _TURN.reset(token)


def test_a_restricted_entry_refuses_an_address_of_the_view_it_was_not_given() -> None:
    # Kills: `peers` / `groups` limiting what the tools list but not what a call may name.
    view = AddressView(("alpha", "beta"), {"team": ("alpha", "beta")})
    send = Send(params={"peers": ["alpha"]})
    send.select(view)
    assert isinstance(send.resolve("send", {"to": "alpha", "message": "m"}), Call)
    assert isinstance(send.resolve("send", {"to": "team", "message": "m"}), Call)
    assert send.resolve("send", {"to": "beta", "message": "m"}).startswith("[send]")
    delegate = DelegateTo(params={"groups": []})
    delegate.tools(view, {})
    assert delegate.resolve("delegate_to_team", {"task": "t"}).startswith("[send]")
    assert isinstance(delegate.resolve("delegate_to_beta", {"task": "t"}), Call)


def test_a_restricted_entry_still_refuses_when_nothing_matches_and_before_it_saw_a_view() -> None:
    # Kills: a restriction that only holds after tools(): the fallback is explicit, a closed list stays closed.
    view = AddressView(("alpha", "beta"), {"team": ("alpha", "beta")})
    closed = Send(params={"peers": [], "groups": []})
    closed.select(view)
    for target in ("alpha", "beta", "team"):
        assert str(closed.resolve("send", {"to": target, "message": "m"})).startswith("[send]")
    assert str(closed.resolve("send", {"to": "ghost", "message": "m"})).startswith("[send]")  # not in the view at all
    # before any view: an address is judged by peers OR groups, whichever lets it through (the documented fallback)
    fresh = Send(params={"peers": ["alpha"], "groups": []})
    assert isinstance(fresh.resolve("send", {"to": "alpha", "message": "m"}), Call)
    assert str(fresh.resolve("send", {"to": "beta", "message": "m"})).startswith("[send]")
    wide = Send()
    assert isinstance(wide.resolve("send", {"to": "anything", "message": "m"}), Call)
    # a name that is a peer in the view is judged by peers only, even if a group pattern would let it through
    both = Send(params={"peers": ["alpha"], "groups": ["*"]})
    both.select(view)
    assert str(both.resolve("send", {"to": "beta", "message": "m"})).startswith("[send]")
    assert isinstance(both.resolve("send", {"to": "team", "message": "m"}), Call)


def test_resolve_before_tools_honours_end_and_after_an_undeclared_tools_call_ignores_it() -> None:
    # Kills: the unknown state treated as "undeclared" (end silently dropped) or the reverse after tools()
    send = Send()
    assert send._end_declared is None
    assert (
        send.resolve("send", {"message": "m", "intent": "inform", "end": True}).ends is True
    )  # not known yet: honoured
    send.tools(AddressView(("alpha",), {}), {"spec": {}})  # no turn_end: no `end` option
    assert send._end_declared is False
    assert send.resolve("send", {"message": "m", "intent": "inform", "end": True}).ends is False
    send.tools(AddressView(("alpha",), {}), {"spec": {"turn_end": {}}})
    assert send._end_declared is True
    assert send.resolve("send", {"message": "m", "intent": "inform", "end": True}).ends is True


def test_end_is_ignored_when_the_tool_does_not_declare_it() -> None:
    view = AddressView(("alpha",), {})
    send = Send()
    (tool,) = send.tools(view, {"spec": {}})  # no turn_end: no `end` option
    assert "end" not in tool["parameters"]["properties"]
    assert send.resolve("send", {"message": "m", "end": True}) == send.resolve("send", {"message": "m"})
