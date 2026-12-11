#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``turn_end``: the call a turn makes when it ended nothing itself, and the rule that an answer is sent once."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.lib.comm.headers import merge_headers
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.message import message_envelope
from mas.library.standard.lib.comm.receive_host import Paused, ReceiveHost, trace_of
from mas.library.standard.lib.comm.turn_end import END_HEADER, check_end, current_turn_id, note_end
from mas.library.standard.lib.stack.trace import child_traceparent
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, inbound_send
from mas.runtime.boundary.send_api import AddressView, build_send_api
from mas.runtime.boundary.turn_end import EndCall, TurnContext, TurnEnd, TurnEndError, build_turn_end

SESSION = "s1"
STATE = ("turn_no", "routed", "settled", "rounds", "elapsed")  # the turn counters of the inbox checkpoint
RING = ["a1", "a2", "a3", "a4"]


SEND = "send"
REPLY = {"call": "reply"}


def _send(to: str = "") -> dict[str, Any]:
    return {"call": "send", "with": {**({"to": to} if to else {}), "end": True}}


def _entry(**params: Any) -> TurnEnd:
    return build_turn_end({"params": params})  # the built-in plugin: the binding names no type


SENDS = {"communication": {"send_api": ["send"]}}  # an agent spec with the send API


def check_turn_end(raw: Any, agent: str, reach: dict[str, AddressView], spec: Any = SENDS) -> TurnEnd:
    plugin = build_turn_end(raw)
    plugin.check(agent, reach, spec)
    return plugin


def _to(to: str, error: Any = None, **params: Any) -> TurnEnd:
    """A regular end sends the answer to ``to``; ``error`` ``send`` sends a failure there too."""
    given = error if isinstance(error, dict) else _send(to) if error == SEND else None
    return _entry(end=_send(to), **({"error": given} if given else {}), **params)


class Net:
    """Agents on one session, each with its own inbox and a scripted model.

    A turn's text is the agent's name wrapped round what it received. ``llm_sends`` is what the scripted model does
    on its own: sends of the ``inform`` intent to the agents it names, in order, as the send tool would.
    """

    def __init__(
        self,
        ids: list[str],
        plugins: dict[str, Any],
        *,
        llm_sends: dict[str, list[str]] | None = None,
        ends: dict[str, list[str]] | None = None,
        fails: set[str] | None = None,
    ) -> None:
        self.ids = ids
        self.llm_sends = llm_sends or {}
        self.ends = (
            ends or {}
        )  # the sends of a model that carry the end marker, in order: an agent, `user` or `` (no one)
        self.fails = fails or set()  # agents whose model call fails
        self.sent_headers: list[dict[str, str]] = []
        self.turns: dict[str, int] = dict.fromkeys(ids, 0)
        self.received: list[tuple[str, str, str, str]] = []  # (recipient, sender, id, text)
        self.sends: list[tuple[str, str]] = []  # what turn end calls sent: (dest, id)
        self.said: list[tuple[str, str]] = []  # what turn end calls said to the user: (agent, text)
        self.hosts: dict[str, ReceiveHost] = {}
        for agent in ids:
            host = ReceiveHost(SessionTurnMailbox(), open_sessions={SESSION}, plugin=Inbox(merge="per_message"))
            host.bind(agent, SESSION, self._script(agent))
            if agent in plugins:
                host.set_turn_end(agent, plugins[agent], call=self._call(agent))
            host.start_worker(agent, SESSION)
            self.hosts[agent] = host

    def put(
        self, sender: str, dest: str, text: str, *, intent: str = "inform", mid: str = "", marks: dict | None = None
    ) -> Any:
        headers = {"traceparent": child_traceparent(merge_headers(None).get("traceparent")), **(marks or {})}
        env, _ = message_envelope(
            sender=sender, recipient=dest, body=text, session=SESSION, intent=intent, headers=headers, message_id=mid
        )
        return self.hosts[dest].put(env)

    def _call(self, sender: str) -> Any:
        """A ``send`` or ``reply`` call as the send tool makes it: it ends the turn, with the turn's id."""

        def call(name: str, args: dict[str, Any], headers: dict[str, str] | None = None) -> str:
            dest = str(args.get("to") or "") if name == "send" else inbound_send().sender  # type: ignore[union-attr]
            mark = {**(headers or {}), END_HEADER: "1"}
            check_end(sender, dest, mark)
            mid = current_turn_id(sender)
            self.sends.append((dest, mid))
            if headers:
                self.sent_headers.append(headers)
            out = self.put(sender, dest, args["message"], mid=mid, marks=mark) if dest != "user" else ""
            if dest == "user":  # the run's user mailbox
                self.said.append((sender, args["message"]))
            note_end(sender, dest, "inform", mid, mark)
            return out

        return call

    def _script(self, agent: str) -> Any:
        def run(text: str) -> str:
            self.turns[agent] += 1
            if sum(self.turns.values()) > 60:  # a ring that does not stop must fail, not spin
                raise RuntimeError("runaway ring")
            if agent in self.fails:
                raise RuntimeError("model down")
            out = f"{agent}({text})"
            for dest in self.llm_sends.get(agent, ()):  # the model's informational sends, as tool calls of the turn
                self.put(agent, dest, out)
            for dest in self.ends.get(agent, ()):  # the sends that end the turn, as the send tool makes them
                mark = {END_HEADER: "1"}
                if check_end(agent, dest, mark):  # a resumed turn makes its termination again: not sent
                    continue
                if dest not in ("", "user"):
                    self.put(agent, dest, out, mid=current_turn_id(agent), marks=mark)
                note_end(agent, dest, "inform", current_turn_id(agent), mark)
            return out

        return run

    def count(self, recipient: str) -> int:
        """Messages the inbox of ``recipient`` delivered (taken and run), after letting its worker finish."""
        host = self.hosts[recipient]
        host.wait_quiet()
        time.sleep(0.05)
        return host.counts.delivered

    def answers(self, n: int = 1, timeout: float = 5.0) -> list[tuple[str, str]]:
        end = time.time() + timeout
        while time.time() < end and len(self.said) < n:
            time.sleep(0.02)
        time.sleep(0.1)  # let a ring that should have stopped show it did not
        return list(self.said)

    def close(self) -> None:
        for host in self.hosts.values():
            host.close()


@pytest.fixture
def make_net():
    nets: list[Net] = []

    def make(*args: Any, **kwargs: Any) -> Net:
        nets.append(Net(*args, **kwargs))
        return nets[-1]

    yield make
    for net in nets:
        net.close()


def _events(host: ReceiveHost, kind: str) -> list[Any]:
    return [e for e in host.events if e.kind == kind]


# --- the four rules of the send -------------------------------------------------------------------------------


def test_an_informational_send_then_an_implicit_end_forwards_once(make_net: Any) -> None:
    net = make_net(["a1", "a2", "a3"], {"a1": _to("a2")}, llm_sends={"a1": ["a2", "a3"]})
    net.hosts["a1"].run_request("a1", SESSION, "go")  # two informational sends, one of them to the next hop
    assert net.count("a3") == 1  # the model's own message
    assert net.count("a2") == 2  # its own message, and the one the default action handed on
    assert len(net.sends) == 1
    assert _outcomes(net, "a1") == ["no_send"]


def test_a_send_that_ends_the_turn_forwards_nothing(make_net: Any) -> None:
    net = make_net(["a1", "a2", "a3"], {"a1": _to("a2")}, ends={"a1": ["a3"]})
    net.hosts["a1"].run_request("a1", SESSION, "go")  # the end goes to a3, not to the default action's agent
    assert net.count("a3") == 1 and net.count("a2") == 0
    assert net.sends == [] and _outcomes(net, "a1") == ["send"]


@pytest.mark.parametrize("second", ["a3", "a2"])
def test_two_sends_that_end_the_turn_refuse_the_second(make_net: Any, second: str) -> None:
    net = make_net(["a1", "a2", "a3"], {"a1": _to("a2")}, ends={"a1": ["a2", second]})
    net.hosts["a1"].run_request("a1", SESSION, "go")  # the refusal comes after the termination: it stands
    assert net.count("a2") == 1 and net.count("a3") == 0
    assert net.sends == []
    assert [e.reason for e in _events(net.hosts["a1"], "turn_end.after_end")] == [
        "this turn already ended: it passed its token and sends nothing more"
    ]


def test_a_turn_that_fails_after_its_termination_ends_with_it(make_net: Any) -> None:
    """Kills: an empty model reply after a pass send failed the turn, its error call was refused as a second send
    ('this turn already ended') and the run failed."""
    net = make_net(["a1", "a2"], {"a1": _to("a2", error="send")}, ends={"a1": ["a2"]})
    inner = net.hosts["a1"]._runs[("a1", SESSION)]

    def run(text: str) -> str:
        inner(text)
        raise RuntimeError("agent 'a1' turn failed: The agent ended without a text answer")

    net.hosts["a1"].bind("a1", SESSION, run)
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert net.count("a2") == 1 and net.sends == []  # the token went on once; no error call
    assert _outcomes(net, "a1") == ["send"]
    assert len(_events(net.hosts["a1"], "turn_end.after_end")) == 1


def test_nothing_is_sent_after_the_turn_ended(make_net: Any) -> None:
    net = make_net(["a1", "a2", "a3"], {"a1": _to("a2")}, ends={"a1": ["a2"]})
    inner = net.hosts["a1"]._runs[("a1", SESSION)]

    def run(text: str) -> str:
        out = inner(text)
        with pytest.raises(AgentCommError, match="already ended"):
            net.put("a1", "a3", "after the end")  # an informational send once the token is passed
        return out

    net.hosts["a1"].bind("a1", SESSION, run)
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert net.count("a2") == 1 and net.count("a3") == 0


def test_an_end_with_no_one_named_still_ends_the_turn(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")}, ends={"a1": [""]})
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert net.count("a2") == 0 and net.sends == []


def test_a_silent_model_is_sent_for_exactly_once(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")})
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert net.count("a2") == 1
    (dest, mid) = net.sends[0]
    assert dest == "a2" and mid.startswith("turn-end:") and mid.endswith(":a1:1")
    assert net.received == []


def test_a_turn_waiting_for_a_human_ends_once_when_the_answer_carries_it_on(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")})
    a1 = net.hosts["a1"]
    a1.bind("a1", SESSION, lambda text: Paused("a1 waits"))
    a1.run_request("a1", SESSION, "go")
    assert net.count("a2") == 0 and net.sends == []  # paused: nothing sent yet
    a1.resume_paused("a1", SESSION, lambda: "a1 done")  # the human's answer carries the same turn on
    assert net.count("a2") == 1 and [mid[-5:] for _, mid in net.sends] == [":a1:1"]
    assert a1.resume_paused("a1", SESSION, lambda: "other") == "other" and len(net.sends) == 1  # nothing paused


def test_the_same_turn_replayed_after_a_restore_is_one_delivery(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")})
    a1 = net.hosts["a1"]
    a1.state.before_snapshot()
    before = {name: dict(getattr(a1.state, name)) for name in ("turn_no", "routed", "settled", "rounds", "elapsed")}
    trace = trace_of(child_traceparent(None))

    def replay() -> None:
        for name, value in before.items():
            setattr(a1.state, name, dict(value))
        a1.state.after_restore()
        with a1.mailbox.lock(SESSION, "a1"):
            a1._run_counted(("a1", SESSION), a1._runs[("a1", SESSION)], "go", delegated=False, trace=trace)

    replay()
    replay()  # the resumed turn runs again, with the id it had
    assert net.count("a2") == 1
    assert len({mid for _, mid in net.sends}) == 1 and len(net.sends) == 2
    assert _events(net.hosts["a2"], "duplicate")


def test_a_send_that_ended_the_turn_replayed_after_a_restore_is_one_delivery(make_net: Any) -> None:
    """A checkpoint taken after the end send is restored into a new inbox; the replayed turn sends its end again."""
    net = make_net(["a1", "a2"], {"a1": _to("a2")}, ends={"a1": ["a2"]})
    a1 = net.hosts["a1"]
    taken: dict[str, Any] = {}
    script = a1._runs[("a1", SESSION)]

    def run(text: str) -> str:
        out = script(text)  # the model sends its end
        a1.state.before_snapshot()  # a checkpoint inside the turn, after the send
        taken.update({n: dict(getattr(a1.state, n)) for n in ("turn_no", "routed", "settled", "rounds", "elapsed")})
        return out

    a1.bind("a1", SESSION, run)
    a1.run_request("a1", SESSION, "go")
    assert net.count("a2") == 1
    fresh = ReceiveHost(SessionTurnMailbox(), open_sessions={SESSION})
    fresh.set_turn_end("a1", _to("a2"), call=net._call("a1"))
    fresh.bind("a1", SESSION, script)  # the resumed turn sends its end again, with the same id
    for name in ("turn_no", "routed", "settled", "rounds", "elapsed"):
        setattr(fresh.state, name, dict(taken[name]))
    fresh.state.after_restore()
    trace = next(iter(taken["routed"])).split(":")[1]
    fresh._run_counted(("a1", SESSION), fresh._runs[("a1", SESSION)], "go", delegated=False, trace=trace)
    assert net.count("a2") == 1  # the sender dropped the repeat of its termination
    assert net.sends == []


def test_a_delegation_returns_to_its_caller_once(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a2": _to("a1")})
    result = net.put("a1", "a2", "do it", intent="task")
    assert result == "a2(do it)"
    assert net.sends == []  # no second route: the caller waited for the answer
    assert net.count("a1") == 0


def test_a_delegated_turn_cannot_also_end_by_a_send(make_net: Any) -> None:
    net = make_net(["a1", "a2", "a3"], {"a2": _to("a3")}, ends={"a2": ["a3"]})
    with pytest.raises(AgentCommError, match="answers the agent that delegated it"):
        net.put("a1", "a2", "do it", intent="task")
    assert net.count("a3") == 0  # one token: it goes back to a1, not on to a3


def test_a_failed_send_is_surfaced_and_not_retried() -> None:
    calls: list[str] = []

    def refuse(name: str, args: dict[str, Any], headers: Any = None) -> str:
        calls.append(name)
        return "[send] peer 'a2' is unavailable"

    host = ReceiveHost(SessionTurnMailbox(), open_sessions={SESSION})
    host.bind("a1", SESSION, lambda text: "result")
    host.set_turn_end("a1", _to("a2"), call=refuse)
    with pytest.raises(AgentCommError, match="unavailable"):
        host.run_request("a1", SESSION, "go")
    assert len(calls) == 1
    assert host._settled == {}  # not settled: a retry of the turn sends again, with the same id


def test_a_turn_with_a_failed_send_does_not_count_as_routed(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")})
    host = net.hosts["a1"]

    def run(text: str) -> str:
        with pytest.raises(KeyError):
            net.put("a1", "nobody", "lost")  # the model's send fails: no such agent
        return "kept talking"

    host.bind("a1", SESSION, run)
    host.run_request("a1", SESSION, "go")
    assert net.count("a2") == 1  # the default action still sent: nothing of the model's was delivered


# --- the ring ------------------------------------------------------------------------------------------------


def _ring(**bound: Any) -> dict[str, Any]:
    to_user = {"call": "send", "with": {"to": "user", "end": True}}  # a request past its bound tells the user
    return {a: _to(RING[(i + 1) % len(RING)], error=to_user, **bound) for i, a in enumerate(RING)}


def test_a_ring_of_four_passes_the_answer_on_and_stops_at_the_bound(make_net: Any) -> None:
    net = make_net(RING, _ring(max_turns=3))  # a model that never calls a send tool
    net.hosts["a1"].run_request("a1", SESSION, "go")
    answers = net.answers()
    assert len(answers) == 1  # nothing returned to the original caller mid-ring
    assert answers[0][0] == "a1" and "round_limit" in answers[0][1]  # the bound is an error of a1, told to the user
    assert net.turns == dict.fromkeys(RING, 3)  # three laps: the fourth arrival at a1 runs no turn
    assert "a4(a3(a2(a1(" in answers[0][1]  # the last answer, as it reached a1
    assert {dest for dest, _ in net.sends} == {"a2", "a3", "a4", "a1", "user"}
    assert len({mid for _, mid in net.sends}) == len(net.sends)  # one distinct id per turn end


def test_two_user_requests_are_two_round_counters(make_net: Any) -> None:
    net = make_net(RING, _ring(max_turns=2))
    net.hosts["a1"].run_request("a1", SESSION, "one")
    net.hosts["a1"].run_request("a1", SESSION, "two")
    answers = net.answers(2)
    assert len(answers) == 2 and answers[0][1] != answers[1][1]
    assert all("round_limit" in text for _, text in answers)
    assert net.turns["a1"] == 4  # two laps for each request, not four for one


def test_an_open_trace_continues_and_an_unseen_one_opens_a_request() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    key = ("a1", SESSION)
    mine, other = "a" * 32, "b" * 32
    assert host._begin_request(key, mine)[:2] == (mine, 0)
    assert host._begin_request(key, mine)[:2] == (mine, 1)  # the ring came round
    assert host._requests[(*key, mine)].rounds == 2
    host._begin_request(key, other)
    assert host._requests[(*key, other)].rounds == 1
    fresh, _, _ = host._begin_request(key, "")  # no trace id: new, and it gets one
    assert len(fresh) == 32 and host._requests[(*key, fresh)].rounds == 1


# --- actions and params -----------------------------------------------------------------------------------------


def test_the_bound_is_labelled() -> None:
    entry = _to("n", max_turns=3, max_s=5)
    assert entry.stop(2, 4.9) is None
    assert entry.stop(3, 0).reason == "round_limit"  # type: ignore[union-attr]
    assert entry.stop(0, 5.0).reason == "deadline"  # type: ignore[union-attr]


def test_the_plugin_returns_the_call_for_each_outcome() -> None:
    plugin = _entry(end=_send("n"), error=REPLY)
    assert plugin.end(TurnContext()) == EndCall("send", {"to": "n", "end": True})
    assert plugin.end(TurnContext("error", error="down")) == EndCall("reply", {})
    assert _entry().end(TurnContext()) is None  # nothing configured: nothing is sent
    assert _entry(end=_send("n")).end(TurnContext("error")) is None  # no error call: the failure is raised


def test_explicit_ends_stop_at_the_bound_too(make_net: Any) -> None:
    """Every agent ends its turns itself: the bound still stops the request, as an error told to the user."""
    ends = {a: [RING[(i + 1) % 4]] for i, a in enumerate(RING)}
    net = make_net(RING, _ring(max_turns=2), ends=ends)
    net.hosts["a1"].run_request("a1", SESSION, "go")
    answers = net.answers()
    assert [(agent, "round_limit" in text) for agent, text in answers] == [("a1", True)]
    assert net.turns == dict.fromkeys(RING, 2) and [dest for dest, _ in net.sends] == ["user"]


def test_a_delegation_is_not_cut_by_the_bound(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a2": _to("a1", max_turns=1)})
    assert net.put("a1", "a2", "one", intent="task") == "a2(one)"
    assert net.put("a1", "a2", "two", intent="task") == "a2(two)"


@pytest.mark.parametrize(
    ("params", "needle"),
    [
        ({"end": "send"}, "turn_end end is {call"),
        ({"end": {"call": "send", "to": "a2"}}, "turn_end end is {call"),
        ({"end": {"call": "send", "with": {"to": "a2"}}}, "must end the turn"),
        ({"error": {"call": "nowhere"}}, "not a tool of the agent's send APIs"),
        ({"end": {"call": "send", "with": {"to": "a2", "end": "yes"}}}, "end is true or false"),
        ({"max_turns": 0}, "integer of at least 1"),
        ({"max_turns": 0.5}, "integer of at least 1"),
        ({"max_turns": True}, "integer of at least 1"),
        ({"max_s": 0}, "positive number"),
        ({"next": 1}, "unexpected keyword argument 'next'"),
    ],
)
def test_params_that_do_not_fit_are_refused(params: dict, needle: str) -> None:
    with pytest.raises(TurnEndError, match=needle):
        check_turn_end({"params": params}, "a1", {})


def _reach(**peers: list[str]) -> dict[str, AddressView]:
    return {agent: AddressView(tuple(to)) for agent, to in peers.items()}


def test_a_send_with_no_to_is_checked_against_the_agents_view() -> None:
    ring = {"params": {"end": _send(), "max_turns": 2}}
    assert check_turn_end(ring, "a1", _reach(a1=["a2"], a2=["a1"])).end(TurnContext()).name == "send"  # type: ignore
    check_turn_end({"params": {"end": _send()}}, "a3", _reach(a3=[]))  # the end of a chain ends with no one named
    check_turn_end({"params": {"end": _send("a2")}}, "a1", _reach(a1=["a2", "a3"]))  # a named to: no guess
    check_turn_end({"params": {"error": REPLY}}, "a1", _reach(a1=["a2"], a2=["a1"]))


@pytest.mark.parametrize(
    ("reach", "needle"),
    [
        (_reach(a1=["a2", "a3"]), "calls send with no to and the agent reaches"),
        (_reach(a1=["a2"], a2=["a3"], a3=["a1"]), "round a1 -> a2 -> a3 -> a1 with no bound"),
    ],
)
def test_a_view_that_does_not_fit_is_refused(reach: dict, needle: str) -> None:
    with pytest.raises(TurnEndError, match=needle):
        check_turn_end({"params": {"end": _send()}}, "a1", reach)


class _Link:
    """A link that records the sends the send API makes: (recipient, text, intent, message id)."""

    HONOURED_SEND_INTENTS = frozenset({"task", "inform", "publish"})

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str, str]] = []

    def send(self, agent_id: str, text: str, *, context: Any = None, **_: Any) -> str:
        self.sent.append((agent_id, text, context.intent, context.message_id))
        return "ok"


def test_the_call_goes_through_the_send_tool_with_the_turns_message_id() -> None:
    from mas.library.standard.plugins.system_tools.send import SendTool

    link = _Link()
    manifest = {
        "metadata": {"name": "a1"},
        "spec": {"communication": {"peers": [{"id": "a2", "delegate": False}]}},
    }
    tool = SendTool(comm=link, allowed_peers=["a2"])  # type: ignore[arg-type]
    ctx = SimpleNamespace(
        agent_id="a1",
        manifest=manifest,
        agent_comm=link,
        agent_comm_routes=None,
        delegation_peer_descriptions=None,
        send_peer_descriptions=None,
    )
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={SESSION})
    host.bind("a1", SESSION, lambda text: "result")
    host.set_turn_end(
        "a1",
        _entry(end=_send()),  # no to: the one address of the agent's view
        call=lambda name, args, headers=None: tool.acall_delegate_tool(name, args, headers=headers, ctx=ctx),
    )
    host.run_request("a1", SESSION, "go")
    ((dest, text, intent, mid),) = link.sent
    assert (dest, text, intent) == ("a2", "result", "inform") and mid.startswith("turn-end:")


# --- how a turn ended: the marker and the failure -----------------------------------------------------------


def _outcomes(net: Net, agent: str) -> list[str]:
    return [e.reason for e in _events(net.hosts[agent], "turn_end")]


def test_an_end_to_the_user_is_a_reply_and_the_default_hands_nothing_on(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")}, ends={"a1": ["user"]})
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert _outcomes(net, "a1") == ["reply"] and net.count("a2") == 0


def test_the_outcome_follows_the_turn_into_the_checkpoint(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")}, ends={"a1": ["user"]})
    net.hosts["a1"].run_request("a1", SESSION, "go")
    net.hosts["a1"].state.before_snapshot()
    assert list(net.hosts["a1"].state.settled.values()) == ["reply"]


def test_a_turn_that_just_stops_is_marked_no_send_and_the_default_still_forwards(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")})
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert _outcomes(net, "a1") == ["no_send"] and net.count("a2") == 1


def test_a_turn_that_ended_on_its_own_is_marked_send(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")}, ends={"a1": ["a2"]})
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert _outcomes(net, "a1") == ["send"]


def test_a_failed_turn_is_marked_error_and_goes_up_by_default(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")}, fails={"a1"})
    with pytest.raises(RuntimeError, match="model down"):
        net.hosts["a1"].run_request("a1", SESSION, "go")
    assert _outcomes(net, "a1") == ["error"] and net.count("a2") == 0


def test_a_failed_turn_can_be_sent_on_as_an_error_field(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2", error="send")}, fails={"a1"})
    out = net.hosts["a1"].run_request("a1", SESSION, "go")
    assert out == "a1 failed: model down" and net.count("a2") == 1
    assert net.sent_headers == [{"x-mas-turn-error": "a1"}]  # a field the receiver reads, not a text it parses
    assert _outcomes(net, "a1") == ["error"]


def test_a_delegation_failure_goes_to_its_caller_whatever_error_says(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a2": _to("a1", error="send")}, fails={"a2"})
    with pytest.raises(Exception, match="model down"):
        net.put("a1", "a2", "do it", intent="task")


@pytest.mark.parametrize(("params", "fails"), [({"end": REPLY}, set()), ({"error": REPLY}, {"a2"})])
def test_reply_answers_the_sender_of_the_message_that_started_the_turn(
    make_net: Any, params: dict, fails: set[str]
) -> None:
    net = make_net(["a1", "a2"], {"a2": _entry(**params)}, fails=fails)
    net.put("a1", "a2", "check this")
    assert net.count("a2") == 1 and net.count("a1") == 1
    assert [dest for dest, _ in net.sends] == ["a1"]
    assert net.sent_headers == ([{"x-mas-turn-error": "a2"}] if fails else [])


def test_a_ring_ends_at_the_agent_that_answers(make_net: Any) -> None:
    net = make_net(RING, {a: _to(RING[(i + 1) % 4]) for i, a in enumerate(RING)}, ends={"a3": ["user"]})
    net.hosts["a1"].run_request("a1", SESSION, "go")
    assert net.count("a3") == 1 and net.count("a4") == 0 and net.count("a1") == 0


def test_request_counters_are_in_the_checkpoint(make_net: Any) -> None:
    net = make_net(RING, _ring(max_turns=9))
    net.hosts["a1"].run_request("a1", SESSION, "go")
    net.answers()
    a2 = net.hosts["a2"]
    a2.state.before_snapshot()
    rounds, elapsed = dict(a2.state.rounds), dict(a2.state.elapsed)
    assert list(rounds.values()) and all(0 <= t < 60 for t in elapsed.values())  # time since, not a clock reading
    fresh = ReceiveHost(SessionTurnMailbox())
    fresh.state.rounds, fresh.state.elapsed = rounds, elapsed
    fresh.state.after_restore()
    assert {k: r.rounds for k, r in fresh._requests.items()} == {tuple(k.split("\t")): r for k, r in rounds.items()}


def test_a_request_past_its_deadline_starts_no_more_turns(make_net: Any) -> None:
    net = make_net(RING, _ring(max_s=1e-6))
    net.hosts["a1"].run_request("a1", SESSION, "go")
    answers = net.answers()
    assert [(agent, "deadline" in text) for agent, text in answers] == [("a1", True)]
    assert net.turns == dict.fromkeys(RING, 1)  # the request came back to a1 too late for a second lap
    assert net.sent_headers[-1] == {"x-mas-turn-error": "a1", "x-mas-turn-bound": "a1"}  # a ring ends


def test_a_reply_call_in_a_turn_the_user_started_is_its_result_and_not_sent_again(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _entry(end=REPLY)})
    assert net.hosts["a1"].run_request("a1", SESSION, "go") == "a1(go)"  # the result answers the user
    assert net.sends == [] and [e.reason for e in _events(net.hosts["a1"], "turn_end.skipped")] == ["answered"]


def _restore(host: ReceiveHost, taken: dict[str, Any]) -> None:
    for name, value in taken.items():
        setattr(host.state, name, dict(value))
    host.state.after_restore()


def test_a_user_turn_replayed_with_its_trace_is_one_delivery(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _to("a2")})
    a1 = net.hosts["a1"]
    a1.state.before_snapshot()
    taken = {n: dict(getattr(a1.state, n)) for n in STATE}
    a1.run_request("a1", SESSION, "go", trace="ab" * 16)
    _restore(a1, taken)
    a1.run_request("a1", SESSION, "go", trace="ab" * 16)  # the same user turn, replayed after a restore
    assert net.count("a2") == 1 and len({mid for _, mid in net.sends}) == 1


def test_a_turn_replayed_after_a_restore_counts_once_against_the_bound(make_net: Any) -> None:
    net = make_net(["a1", "a2"], {"a1": _entry(end=_send("a2"), max_turns=1)})
    a1 = net.hosts["a1"]
    inner, taken = a1._runs[("a1", SESSION)], {}

    def run(text: str) -> str:
        a1.state.before_snapshot()  # a checkpoint inside the turn
        taken.update({n: dict(getattr(a1.state, n)) for n in STATE})
        return inner(text)

    a1.bind("a1", SESSION, run)
    a1.run_request("a1", SESSION, "go", trace="cd" * 16)
    a1.bind("a1", SESSION, inner)
    _restore(a1, taken)
    assert a1.run_request("a1", SESSION, "go", trace="cd" * 16) == "a1(go)"  # not stopped at the bound
    assert net.count("a2") == 1


def test_an_error_call_never_starts_another_error_call(make_net: Any) -> None:
    both = {a: _entry(end=_send(b), error=_send(b), max_turns=2) for a, b in (("a1", "a2"), ("a2", "a1"))}
    net = make_net(["a1", "a2"], both)
    net.hosts["a1"].run_request("a1", SESSION, "go")
    end = time.time() + 5
    while time.time() < end and not _events(net.hosts["a2"], "refuse"):  # a2's error turn failed and went up
        time.sleep(0.02)
    time.sleep(0.3)  # time for a loop to show itself
    # a2's turn after it fails and goes up, nothing more
    assert net.sent_headers == [{"x-mas-turn-error": "a1", "x-mas-turn-bound": "a1"}]
    assert net.turns == {"a1": 2, "a2": 2}


@pytest.mark.parametrize(
    ("end", "reach", "needle"),
    [
        (_send("a2"), _reach(a1=["a2", "a3"], a2=["a1"]), "round a1 -> a2 -> a1 with no bound"),
        (_send("a1"), _reach(a1=["a2"]), "sends to 'a1', which the agent does not reach"),
        (_send("zz"), _reach(a1=["a2"]), "sends to 'zz', which the agent does not reach"),
    ],
)
def test_a_named_to_is_checked_like_the_one_address(end: dict, reach: dict, needle: str) -> None:
    with pytest.raises(TurnEndError, match=needle):
        check_turn_end({"params": {"end": end}}, "a1", reach)
    if "round" in needle:
        check_turn_end({"params": {"end": end, "max_turns": 3}}, "a1", reach)  # a bound makes the cycle fine


def test_call_send_is_refused_for_an_agent_with_no_send_api() -> None:
    with pytest.raises(TurnEndError, match="'send', which is not a tool of the agent's send APIs"):
        check_turn_end({"params": {"end": _send()}}, "a1", _reach(a1=["a2"]), spec={})
    check_turn_end({"params": {"end": REPLY}}, "a1", _reach(a1=["a2"]), spec={})  # reply is always callable


def _tool_host(link: Any, peers: list[str], run: Any) -> ReceiveHost:
    """A host whose turn end and model calls go through one send tool over ``link`` (not an inbox)."""
    from mas.library.standard.plugins.system_tools.send import SendTool

    manifest = {
        "metadata": {"name": "a1"},
        "spec": {"turn_end": {}, "communication": {"peers": [{"id": p, "delegate": False} for p in peers]}},
    }
    tool = SendTool(comm=link, allowed_peers=peers, apis=build_send_api({"communication": {"send_api": ["send"]}}))
    ctx = SimpleNamespace(
        agent_id="a1",
        manifest=manifest,
        agent_comm=link,
        agent_comm_routes=None,
        delegation_peer_descriptions=None,
        send_peer_descriptions=None,
    )
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={SESSION})
    host.bind("a1", SESSION, lambda text: run(tool, ctx))
    host.set_turn_end(
        "a1",
        _entry(end=_send(peers[0])),
        call=lambda name, args, headers=None: tool.acall_delegate_tool(name, args, headers=headers, ctx=ctx),
    )
    return host


def test_a_termination_over_a_transport_is_recorded_by_the_sender() -> None:
    import asyncio

    link = _Link()  # a transport: the receiver's inbox is elsewhere, nothing here sees the message arrive

    def run(tool: Any, ctx: Any) -> str:
        args = {"to": "a3", "message": "yours", "end": True}
        assert asyncio.run(tool.acall_delegate_tool("send", args, ctx=ctx)) == "ok"
        return "done"

    host = _tool_host(link, ["a2", "a3"], run)
    host.run_request("a1", SESSION, "go")
    assert [dest for dest, *_ in link.sent] == ["a3"]  # the turn end call to a2 is not made
    assert [e.reason for e in _events(host, "turn_end")] == ["send"]


def test_an_end_send_that_cannot_be_addressed_is_refused_and_sends_nothing() -> None:
    import asyncio

    link, told = _Link(), []

    def run(tool: Any, ctx: Any) -> str:
        told.append(asyncio.run(tool.acall_delegate_tool("send", {"message": "x", "end": True}, ctx=ctx)))
        return "done"

    host = _tool_host(link, ["a2", "a3"], run)
    host.run_request("a1", SESSION, "go")
    assert told == ["[send] more than one address: name one in `to`"]
    assert [dest for dest, *_ in link.sent] == ["a2"]  # only the turn end call: the refused send ended nothing


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_default_refuses_a_non_finite_max_s(bad: float) -> None:
    from mas.library.standard.plugins.turn_end.default import DefaultCall

    with pytest.raises(TurnEndError):
        DefaultCall(max_s=bad)
