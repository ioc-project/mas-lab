#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A receive API plugin answers each message with one action of a closed set; the host applies it."""

from __future__ import annotations

from typing import Any

import pytest
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import FORWARD_LIMIT, ReceiveHost
from mas.library.standard.plugins.receive_api.base import ReceiveBase
from mas.library.standard.plugins.receive_api.forward import Forward
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.boundary.receive_api import AgentView, Decision, Envelope, InboxView


def _env(**overrides: Any) -> Envelope:
    values: dict[str, Any] = {
        "id": "1",
        "session": "s1",
        "sender": "a",
        "recipient": "b",
        "sent_at": 1.0,
        "body": "hi",
        "fields": {"intent": "task"},
        "headers": {},
    }
    values.update(overrides)
    return Envelope(**values)


class Fixed(ReceiveBase):
    """A plugin that always answers with one decision."""

    plugin_id = "fixed"

    def __init__(self, decision: Decision, **options: Any) -> None:
        super().__init__(**options)
        self.decision = decision

    def decide(self, env: Envelope, view: InboxView, agent: AgentView) -> Decision:
        return self.decision


def _host(plugins: dict[str, ReceiveBase]) -> tuple[ReceiveHost, list[tuple[str, str]]]:
    ran: list[tuple[str, str]] = []
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    for agent, plugin in plugins.items():
        host.set_plugin(agent, plugin)
        host.bind(agent, "s1", lambda text, agent=agent: ran.append((agent, text)) or f"{agent}:{text}")
    return host, ran


def test_a_decision_is_one_action_of_the_closed_set() -> None:
    with pytest.raises(ValueError, match="unknown receive action"):
        Decision("explode")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="forward needs an address"):
        Decision("forward")
    with pytest.raises(ValueError, match="unknown receive action"):
        Decision("resume")  # type: ignore[arg-type]


def test_the_default_decision_follows_the_old_hooks() -> None:
    plugin = ReceiveBase()
    idle, running = AgentView("idle"), AgentView("running")
    view = InboxView(depth=0, oldest_age_s=0.0)
    assert plugin.decide(_env(), view, idle) == Decision("start")
    assert plugin.decide(_env(fields={"intent": "publish"}), view, idle) == Decision("queue", at="tail")
    assert ReceiveBase(when_busy="busy").decide(_env(), view, running) == Decision("decline", reason="busy")
    assert ReceiveBase(when_busy="drop").decide(_env(), view, running) == Decision("drop")
    assert ReceiveBase(when_busy="inject").decide(_env(), view, running) == Decision("steer")
    assert ReceiveBase(when_busy="inject").decide(_env(), view, idle) == Decision("start")


def test_drop_and_decline_end_the_message_and_the_caller_is_told_of_a_decline() -> None:
    host, ran = _host({"b": Fixed(Decision("drop"))})
    assert host.put(_env()) == "dropped"
    host.set_plugin("b", Fixed(Decision("decline", reason="desk is closed")))
    with pytest.raises(AgentCommError, match="desk is closed"):
        host.put(_env(id="2"))
    assert ran == []


def test_queue_places_the_message_at_the_head_or_the_tail() -> None:
    host, ran = _host({"b": Fixed(Decision("queue", at="tail"))})
    host.put(_env(id="1", body="first"))
    host.set_plugin("b", Fixed(Decision("queue", at="head")))
    host.put(_env(id="2", body="urgent"))
    assert [e.body for e in host.view("b", "s1").pending] == ["urgent", "first"]
    assert ran == []


def test_start_runs_a_turn_in_a_new_context_or_in_the_one_found_by_id(monkeypatch: pytest.MonkeyPatch) -> None:
    host, ran = _host({"b": Fixed(Decision("start"))})
    contexts: list[str] = []
    submit = host._submit
    monkeypatch.setattr(
        host,
        "_submit",
        lambda env, plugin, key, cid, call, context, slot: (
            contexts.append(context) or submit(env, plugin, key, cid, call, context, slot)
        ),
    )
    assert host.put(_env(id="1"), context_id="minted") == "b:hi"
    host.set_plugin("b", Fixed(Decision("start", context="ctx-7")))
    assert host.put(_env(id="2"), context_id="minted") == "b:hi"
    assert contexts == ["minted", "ctx-7"] and len(ran) == 2


def test_forward_hands_the_message_to_another_agent_and_the_caller_gets_its_answer() -> None:
    host, ran = _host({"b": Forward(to="c"), "c": ReceiveBase()})
    assert host.put(_env()) == "c:hi"
    assert ran == [("c", "hi")]  # b ran no turn
    assert any(e.kind == "forward" for e in host.events)


def test_forward_can_be_limited_to_some_intents() -> None:
    host, ran = _host({"b": Forward(to="c", intents=["publish"]), "c": ReceiveBase()})
    assert host.put(_env(id="1")) == "b:hi"  # a task is not forwarded: b answers
    host.put(_env(id="2", fields={"intent": "publish"}, body="news"))
    assert [e.body for e in host.view("c", "s1").pending] == ["news"] and ran == [("b", "hi")]
    with pytest.raises(ValueError, match="needs `to`"):
        Forward()


def test_agents_that_forward_to_each_other_end_in_an_error_not_a_loop() -> None:
    host, ran = _host({"b": Forward(to="c"), "c": Forward(to="b")})
    with pytest.raises(AgentCommError, match=f"forwarded {FORWARD_LIMIT} times"):
        host.put(_env())
    assert ran == []


def test_a_full_inbox_gives_back_the_turn_a_started_message_had_taken() -> None:
    host, ran = _host({"b": Fixed(Decision("start"), limit=1, overflow="drop_newest")})
    host.set_plugin("c", Fixed(Decision("queue")))
    host.bind("c", "s1", lambda text: text)
    host.put(_env(id="0", recipient="c"))  # fills c's inbox
    host.set_plugin("c", Fixed(Decision("start"), limit=1, overflow="drop_newest"))
    assert host.put(_env(id="1", recipient="c")) == "dropped"  # no turn leaks: the host still goes quiet
    assert not host._inflight  # the turn the message had taken was given back
    assert ran == []


def test_a_forwarded_message_with_a_bad_hop_count_starts_again_from_zero() -> None:
    host, _ = _host({"b": Forward(to="c"), "c": ReceiveBase()})
    assert host.put(_env(headers={"x-forward-hops": "many"})) == "c:hi"


def test_the_base_classes_ask_a_subclass_for_what_they_do_not_know() -> None:
    from mas.library.standard.lib.send_api import SendBase
    from mas.runtime.boundary.send_api import AddressView

    base = SendBase()
    for call in (lambda: base.tools(AddressView(), None), lambda: base.owns("x"), lambda: base.resolve("x", {})):
        with pytest.raises(NotImplementedError):
            call()
    assert Forward(to="c").activate(InboxView(depth=1, oldest_age_s=0.0), AgentView("idle")) is False


def test_steer_with_no_running_turn_starts_a_turn_of_its_own() -> None:
    host, ran = _host({"b": Fixed(Decision("steer"))})
    assert host.put(_env()) == "b:hi" and ran == [("b", "hi")]
