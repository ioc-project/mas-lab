#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The release layer: a policy decides whether a reply, or a message this side sends on its own, may leave.

The policies here are fakes (a function behind the contract) and the handler is a function: no protocol, no network.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest
from mas.library.standard.lib.stack import Envelope, ReleaseRefused, StackError
from mas.library.standard.lib.stack.exchange import DIRECTION, GET, IN, NOTIFY, OPERATION, OUT, TASK, Reply, reply_bytes
from mas.library.standard.plugins.release import policy as policies
from mas.library.standard.plugins.release.deny_pattern import DenyPattern
from mas.library.standard.plugins.release.layer import ReleaseLayer
from mas.library.standard.plugins.release.policy import Candidate, Decision, ReleasePolicy


class Scripted(ReleasePolicy):
    """A policy that answers with a function, and records what it was asked."""

    PARAMS_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {}}
    asked: list[Candidate] = []
    answer: Callable[[Candidate], Any] = staticmethod(lambda c: Decision(True, "allowed"))
    closed = 0

    @classmethod
    def from_spec(cls, params: Any) -> Scripted:
        return cls()

    async def decide(self, candidate: Candidate) -> Decision:
        type(self).asked.append(candidate)
        result = type(self).answer(candidate)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    async def aclose(self) -> None:
        type(self).closed += 1


@pytest.fixture(autouse=True)
def _reset() -> None:
    Scripted.asked = []
    Scripted.answer = staticmethod(lambda c: Decision(True, "allowed"))
    Scripted.closed = 0


def layer(**params: Any) -> ReleaseLayer:
    return ReleaseLayer(
        policy={"plugin": "scripted", "params": {}}, plugins={"scripted": Scripted}, agent_id="desk", **params
    )


def request(**meta: Any) -> Envelope:
    return Envelope(payload="question", meta={OPERATION: TASK, DIRECTION: IN, **meta})


async def run(layer_: ReleaseLayer, envelope: Envelope, reply: Any = "the answer") -> tuple[Any, list[Envelope]]:
    seen: list[Envelope] = []

    async def handler(env: Envelope) -> Any:
        seen.append(env)
        return reply

    return await layer_.serve(handler)(envelope), seen


async def test_an_allowed_reply_is_returned_and_the_policy_saw_what_leaves() -> None:
    reply, seen = await run(
        layer(), request(owner="alice", context_id="c1", task_id="t1", metadata={"k": "v"}), "the answer"
    )
    assert reply == "the answer" and len(seen) == 1
    (asked,) = Scripted.asked
    assert asked == Candidate(
        agent_id="desk",
        recipient="alice",
        destination="",
        operation=TASK,
        direction=IN,
        task_id="t1",
        context_id="c1",
        payload=b"the answer",
        metadata=b'{"k":"v"}',
    )


async def test_a_denied_reply_is_refused_with_a_code_and_never_returned() -> None:
    Scripted.answer = staticmethod(lambda c: Decision(False, "matched"))
    with pytest.raises(ReleaseRefused) as refused:
        await run(layer(), request(), "secret text")
    assert refused.value.code == "denied" and "secret" not in str(refused.value)


async def test_the_recipient_is_the_verified_owner_then_the_sender_and_never_the_request_text() -> None:
    await run(layer(), request(sender="bob"))
    await run(layer(), request(sender="bob", owner="alice"))
    await run(layer(), request())
    assert [c.recipient for c in Scripted.asked] == ["bob", "alice", ""]


async def test_a_reply_object_is_judged_by_its_payload() -> None:
    reply = Reply(b'{"task":"t"}', {"status": 200})
    out, _ = await run(layer(), request(**{OPERATION: GET}), reply)
    assert out is reply and Scripted.asked[0].payload == b'{"task":"t"}' and Scripted.asked[0].operation == GET


async def test_a_message_this_side_sends_is_judged_before_it_is_sent() -> None:
    sent: list[Any] = []

    async def handler(env: Envelope) -> Any:
        sent.append(env.payload)
        return None

    Scripted.answer = staticmethod(lambda c: Decision(False, "matched"))
    envelope = Envelope(
        payload=b'{"event":"x"}', meta={OPERATION: NOTIFY, DIRECTION: OUT, "destination": "https://peer.test/hook"}
    )
    with pytest.raises(ReleaseRefused):
        await layer().serve(handler)(envelope)
    assert sent == []  # nothing left
    assert Scripted.asked[0].destination == "https://peer.test/hook" and Scripted.asked[0].direction == OUT

    Scripted.answer = staticmethod(lambda c: Decision(True, "allowed"))
    await layer().serve(handler)(envelope)
    assert sent == [b'{"event":"x"}']


async def test_a_stream_is_refused_before_it_starts() -> None:
    reply_seen: list[Envelope] = []

    async def handler(env: Envelope) -> Any:
        reply_seen.append(env)

    with pytest.raises(ReleaseRefused) as refused:
        await layer().serve(handler)(request(stream=True))
    assert refused.value.code == "streaming" and reply_seen == [] and Scripted.asked == []


@pytest.mark.parametrize(
    "answer, code",
    [
        (lambda c: (_ for _ in ()).throw(RuntimeError("holds the secret text")), "error"),
        (lambda c: "allow", "error"),
        (lambda c: Decision("yes", "ok"), "error"),
    ],
)
async def test_an_exception_or_a_bad_answer_refuses_without_the_policys_words(answer: Any, code: str) -> None:
    Scripted.answer = staticmethod(answer)
    with pytest.raises(ReleaseRefused) as refused:
        await run(layer(), request(), "x")
    assert refused.value.code == code and "secret" not in str(refused.value)


async def test_a_slow_policy_times_out_and_a_late_allow_releases_nothing() -> None:
    async def stubborn(c: Candidate) -> Decision:
        try:
            await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            pass
        return Decision(True, "allowed")  # answers ALLOW after it was told to stop

    Scripted.answer = staticmethod(stubborn)
    with pytest.raises(ReleaseRefused) as refused:
        await run(layer(timeout=0.05), request(), "x")
    assert refused.value.code == "timeout"


async def test_closing_cancels_a_pending_decision_and_closes_the_policy() -> None:
    gate = asyncio.Event()

    async def hold(c: Candidate) -> Decision:
        await gate.wait()
        return Decision(True, "allowed")

    Scripted.answer = staticmethod(hold)
    release = layer()
    pending = asyncio.create_task(run(release, request(), "x"))
    await asyncio.sleep(0.02)
    await release._controller.aclose()
    with pytest.raises(ReleaseRefused) as refused:
        await pending
    assert refused.value.code == "closed" and Scripted.closed == 1
    with pytest.raises(ReleaseRefused):  # a closed layer releases nothing more
        await run(release, request(), "y")


async def test_every_decision_is_one_value_free_event(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[dict[str, Any]] = []
    monkeypatch.setattr("mas.library.standard.plugins.release.controller.publish_record", events.append)
    await run(layer(), request(owner="alice"), "the secret answer")
    Scripted.answer = staticmethod(lambda c: Decision(False, "matched"))
    with pytest.raises(ReleaseRefused):
        await run(layer(), request(owner="alice"), "the secret answer")
    assert [(e["outcome"], e["code"]) for e in events] == [("ok", "allowed"), ("denied", "matched")]
    assert "alice" not in json.dumps(events) and "secret" not in json.dumps(events)


def test_a_row_that_does_not_build_is_refused_with_its_reason() -> None:
    with pytest.raises(StackError, match="not an installed release_policy"):
        ReleaseLayer(policy={"plugin": "nope"})
    with pytest.raises(StackError, match="unknown parameter"):
        ReleaseLayer(policy={"plugin": "scripted"}, plugins={"scripted": Scripted}, extra=1)
    with pytest.raises(StackError, match="timeout"):
        layer(timeout=0)
    with pytest.raises(StackError, match="params"):
        ReleaseLayer(policy={"plugin": "deny-pattern", "params": {}}, plugins={"deny-pattern": DenyPattern})


def test_a_layer_without_a_stack_is_a_plain_member() -> None:
    assert layer().wraps_inbound  # it overrides serve, so a protocol layer below treats the stack as gated


async def test_deny_pattern_matches_and_lets_an_authorized_recipient_receive_a_match() -> None:
    policy = DenyPattern.from_spec({"deny": ["sala[rt]y"], "ignore_case": True})

    def candidate(text: str, recipient: str = "") -> Candidate:
        return Candidate("desk", recipient, "", TASK, IN, "", "", text.encode(), authorized=recipient == "alice")

    assert await policy.decide(candidate("The SALARY is 120k")) == Decision(False, "matched")
    assert await policy.decide(candidate("The weather is fine")) == Decision(True, "allowed")
    assert await policy.decide(candidate("The salary is 120k", "alice")) == Decision(True, "authorized")
    assert await policy.decide(candidate("The salary is 120k", "bob")) == Decision(False, "matched")
    with pytest.raises(policies.ReleaseError, match=r"deny\[0\]"):
        DenyPattern.from_spec({"deny": ["("]})


def test_reply_bytes() -> None:
    assert reply_bytes("é") == "é".encode()
    assert reply_bytes(b"x") == b"x" and reply_bytes(None) == b"" and reply_bytes(Reply("t")) == b"t"


def test_the_policy_is_found_by_name_in_the_registry() -> None:
    built = ReleaseLayer(policy={"plugin": "deny-pattern", "params": {"deny": ["x"]}}, agent_id="desk")
    assert isinstance(built._controller.policy, DenyPattern)


def test_a_received_request_says_what_it_asks_and_that_it_came_in() -> None:
    from mas.library.standard.lib.stack.agent_comm import inbound_envelope

    meta = inbound_envelope("hi", sender="alice").meta
    assert (meta[OPERATION], meta[DIRECTION], meta["sender"]) == (TASK, IN, "alice")


async def test_the_policy_is_told_the_final_outcome_and_only_an_allowed_one_carries_the_content() -> None:
    told: list[policies.Outcome] = []

    class Telling(Scripted):
        def on_release(self, outcome: policies.Outcome) -> None:
            told.append(outcome)
            if outcome.status == "error":
                raise RuntimeError("a policy that fails here changes nothing")

    async def handler(envelope: Envelope) -> Any:
        return Reply(b"the answer", {})

    release = ReleaseLayer(policy={"plugin": "t", "params": {}}, plugins={"t": Telling}, agent_id="desk").serve(handler)
    await release(request())
    Telling.answer = staticmethod(lambda c: Decision(False, "no"))
    with pytest.raises(ReleaseRefused):
        await release(request())
    Telling.answer = staticmethod(lambda c: 1 / 0)
    with pytest.raises(ReleaseRefused):
        await release(request())
    assert [(o.status, o.payload) for o in told] == [("allowed", b"the answer"), ("denied", None), ("error", None)]


async def test_a_cancelled_request_releases_nothing_and_the_policy_is_told() -> None:
    told: list[policies.Outcome] = []

    class Slow(Scripted):
        def on_release(self, outcome: policies.Outcome) -> None:
            told.append(outcome)

    Slow.answer = staticmethod(lambda c: asyncio.sleep(30))

    async def handler(envelope: Envelope) -> Any:
        return Reply(b"x", {})

    release = ReleaseLayer(policy={"plugin": "s", "params": {}}, plugins={"s": Slow}, agent_id="desk").serve(handler)
    task = asyncio.create_task(release(request()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [(o.status, o.payload) for o in told] == [("cancelled", None)]


def test_a_layer_stopped_outside_any_loop_closes_its_policy() -> None:
    layer().stop()
    assert Scripted.closed == 1


async def test_a_layer_stopped_from_a_loop_that_never_served_closes_its_policy() -> None:
    layer().stop()
    await asyncio.sleep(0.05)
    assert Scripted.closed == 1


async def test_a_layer_stopped_from_a_thread_closes_its_policy_on_the_loop_that_served() -> None:
    served = layer()

    async def handler(envelope: Envelope) -> Any:
        return Reply(b"x", {})

    await served.serve(handler)(request())
    await asyncio.to_thread(served.stop)
    assert Scripted.closed == 1


async def test_a_layer_stopped_on_the_loop_that_served_closes_its_policy_there() -> None:
    served = layer()

    async def handler(envelope: Envelope) -> Any:
        return Reply(b"x", {})

    await served.serve(handler)(request())
    served.stop()
    await asyncio.sleep(0.05)
    assert Scripted.closed == 1


def test_a_reply_that_is_not_bytes_text_or_nothing_cannot_be_judged() -> None:
    with pytest.raises(TypeError):
        reply_bytes(object())
    assert Reply(b"a", {"k": 1}).with_payload("b").payload == "b"


PAYROLL = {"policy": "payroll", "policies": {"payroll": {"provider": "static", "params": {"allow": ["alice"]}}}}


async def test_who_the_authorize_policy_allows_is_authorized_and_nobody_else() -> None:
    release = ReleaseLayer(
        policy={"plugin": "scripted", "params": {}}, plugins={"scripted": Scripted}, authorize=PAYROLL, agent_id="desk"
    )
    await run(release, request(owner="alice"))
    await run(release, request(owner="bob"))
    await run(release, request())  # no verified recipient: nobody is authorized
    assert [(c.recipient, c.authorized) for c in Scripted.asked] == [("alice", True), ("bob", False), ("", False)]


async def test_without_an_authorize_policy_nobody_is_authorized() -> None:
    await run(layer(), request(owner="alice"))
    assert Scripted.asked[0].authorized is False


async def test_an_authorize_policy_that_fails_or_is_slow_authorizes_nobody() -> None:
    from mas.library.standard.lib.authorize import Authorizer

    class Broken(Authorizer):
        provider = "broken"
        PARAMS_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {}}

        @classmethod
        def from_spec(cls, params: Any, ctx: Any) -> Broken:
            return cls()

        async def decide(self, subject: str, claims: Any) -> Any:
            if subject == "slow":
                await asyncio.sleep(30)
            raise RuntimeError("what the provider says is not kept")

    release = layer(timeout=0.2)
    release._authorizer = Broken()
    await run(release, request(owner="alice"))
    await run(release, request(owner="slow"))
    assert [c.authorized for c in Scripted.asked] == [False, False]


def test_an_authorize_that_the_host_did_not_inline_or_that_does_not_build_is_refused() -> None:
    with pytest.raises(StackError, match="not inlined"):
        layer(authorize="payroll")
    with pytest.raises(StackError, match="authorize"):
        layer(authorize={"policy": "missing", "policies": {}})


async def test_a_team_kept_somewhere_else_is_read_at_each_decision_so_a_new_member_is_authorized_at_once() -> None:
    members = ["alice"]
    table = {
        "policy": "payroll",
        "policies": {"payroll": {"provider": "team", "params": {"team": "payroll", "source": "directory"}}},
    }
    release = ReleaseLayer(
        policy={"plugin": "scripted", "params": {}},
        plugins={"scripted": Scripted},
        authorize=table,
        services={"directory": lambda team: list(members)},
        agent_id="desk",
    )
    await run(release, request(owner="carol"))
    members.append("carol")  # provisioned while the agent runs
    await run(release, request(owner="carol"))
    assert [c.authorized for c in Scripted.asked] == [False, True]
