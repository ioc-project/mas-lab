#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""In-process group link: fabric, names, channels, identity, headers."""

from __future__ import annotations

import asyncio
import copy
import pickle
from typing import Any

import pytest
from mas.library.standard.lib.comm.capabilities import CAPABILITY_FLAGS, capability_set
from mas.library.standard.lib.comm.headers import MAX_HEADER_COUNT, MAX_HEADER_VALUE, get_headers, validate_headers
from mas.library.standard.lib.comm.local_link import LocalLinkBase
from mas.library.standard.lib.comm.names import namespace_of
from mas.library.standard.lib.comm.payload import label_untrusted_peer
from mas.library.standard.lib.comm.send_context import align_send
from mas.library.standard.plugins.agentcomm.layer import BoundLayer
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric
from mas.library.standard.plugins.agentcomm.stack import StackAgentComm
from mas.library.standard.plugins.agentcomm.trace_context import TraceContextLayer
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, SendContext, inbound_send
from mas.runtime.boundary.receive_api import Envelope
from mas.testkit.contracts.agent_comm import check_agent_comm


def _ack(task: str, **_kw: Any) -> str:
    return f"ack:{task}"


def _labelled(link: LocalGroupAgentComm, text: str) -> str:
    return label_untrusted_peer(text, sender=link.agent_id, intent="publish")


def _links(
    n: int = 3,
    *,
    prefix: str = "acme/lab/mas",
    fabric: LocalGroupFabric | None = None,
    **kwargs: Any,
) -> tuple[LocalGroupFabric, list[LocalGroupAgentComm]]:
    fabric = fabric or LocalGroupFabric(seed=1, deterministic=True)
    kwargs.setdefault("on_request", _ack)
    names = [chr(ord("a") + i) for i in range(n)] if n <= 26 else [str(i) for i in range(n)]
    links = [LocalGroupAgentComm(name=f"{prefix}/{name}", fabric=fabric, **kwargs) for name in names]
    return fabric, links


def _on_request(links: list[LocalGroupAgentComm]):
    def _set(index: int, handler) -> None:
        links[index]._on_request = handler

    return _set


def test_local_and_local_group_share_local_link_base() -> None:
    assert issubclass(LocalAgentComm, LocalLinkBase)
    assert issubclass(LocalGroupAgentComm, LocalLinkBase)


def test_local_link_base_reads_subclass_capability_flags() -> None:
    class _Group(LocalLinkBase):
        CAPABILITIES = capability_set(unicast=True, group=True)

    assert LocalLinkBase().capabilities()["group"] is False
    assert _Group().capabilities()["group"] is True
    assert _Group().capabilities()["unicast"] is True


async def test_check_agent_comm_against_local_group() -> None:
    _, links = _links(3)
    await check_agent_comm(links, on_request=_on_request(links))


async def test_a_send_that_does_not_reply_in_time_fails() -> None:
    import time

    fabric = LocalGroupFabric()
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, reply_timeout_s=0.1)

    def hang(task: str, **_kw: Any) -> str:
        time.sleep(2)
        return task

    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=hang)
    with pytest.raises(AgentCommError, match="reply timed out"):
        await a.asend("b", "hi")


async def test_check_agent_comm_against_stack_and_trace_context() -> None:
    _, links = _links(3)
    stacked = [StackAgentComm(layers=[link, TraceContextLayer()]) for link in links]
    await check_agent_comm(stacked, on_request=_on_request(links))


async def test_stack_injects_fabric_and_run_turn() -> None:
    fabric = LocalGroupFabric(deterministic=True)

    async def run_turn(agent_id: str, task: str, *_args: object) -> str:
        del agent_id
        return f"turn:{task}"

    a = StackAgentComm(
        layers=[{"type": "local-group", "params": {"name": "acme/lab/mas/a"}}],
        fabric=fabric,
        run_turn=run_turn,
    )
    b = StackAgentComm(
        layers=[{"type": "local-group", "params": {"name": "acme/lab/mas/b"}}],
        fabric=fabric,
        run_turn=run_turn,
    )
    assert b.agent_id == "acme/lab/mas/b"
    assert (await a.asend("b", "hi")) == "turn:hi"


async def test_run_turn_is_the_handler() -> None:
    seen: list[tuple[str, str, int, str, str]] = []

    async def run_turn(agent_id: str, task: str, correlation_id: int, caller_call_id: str, context_id: str) -> str:
        seen.append((agent_id, task, correlation_id, caller_call_id, context_id))
        return f"turn:{task}"

    fabric = LocalGroupFabric(deterministic=True)
    a = LocalGroupAgentComm(run_turn, name="acme/lab/mas/a", fabric=fabric)
    b = LocalGroupAgentComm(run_turn, name="acme/lab/mas/b", fabric=fabric)
    assert (await a.asend("b", "hello", correlation_id=7, caller_call_id="call-9", context_id="ctx")) == "turn:hello"
    assert seen == [(b.agent_id, "hello", 7, "call-9", "ctx")]
    assert b.agent_id == "acme/lab/mas/b"


async def test_injected_host_runs_the_short_id() -> None:
    seen: list[str] = []

    def run_turn(agent_id: str, task: str, *_args: object) -> str:
        seen.append(agent_id)
        return f"ok:{agent_id}:{task}"

    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    host = ReceiveHost(SessionTurnMailbox(), server=True, send=run_turn)
    fabric = LocalGroupFabric(deterministic=True)
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, host=host)
    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, host=host)
    assert (await a.asend("b", "refund")) == "ok:b:refund"
    assert seen == ["b"]


async def test_no_handler_raises_instead_of_acking() -> None:
    fabric = LocalGroupFabric(deterministic=True)
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=_ack)
    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric)
    with pytest.raises(AgentCommError, match="no handler"):
        await a.asend("b", "ping")


async def test_string_fabric_is_rejected_and_sessions_do_not_share_state() -> None:
    with pytest.raises(AgentCommError, match="LocalGroupFabric"):
        LocalGroupAgentComm(name="acme/lab/mas/a", fabric="default")  # type: ignore[arg-type]
    first = LocalGroupFabric(deterministic=True)
    LocalGroupAgentComm(name="acme/lab/mas/a", fabric=first, on_request=_ack)
    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=first, on_request=_ack)
    second = LocalGroupFabric(deterministic=True)
    a2 = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=second, on_request=_ack)
    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=second, on_request=_ack)
    assert (await a2.asend("b", "hi")) == "ack:hi"
    assert not hasattr(LocalGroupFabric, "named")
    assert not hasattr(LocalGroupFabric, "reset")


async def test_stop_unregisters_drains_and_rejects() -> None:
    fabric, (a, b) = _links(2, fabric=LocalGroupFabric(deterministic=True))
    seen: list[str] = []
    b.subscribe(lambda msg: seen.append(msg.body))
    channel = a.create_channel("room", members=["a", "b"], options={})
    a.publish(channel, "one")
    assert seen == [_labelled(a, "one")]
    assert b.name in fabric.nodes
    b.stop()
    assert b.name not in fabric.nodes
    with pytest.raises(AgentCommError, match="no peer"):
        await a.asend("b", "late")
    with pytest.raises(AgentCommError, match="stopped"):
        await b.asend("a", "late")
    with pytest.raises(AgentCommError, match="stopped"):
        b.publish(channel, "late")
    LocalGroupAgentComm(name=b.name, fabric=fabric, on_request=_ack)
    assert (await a.asend("b", "again")) == "ack:again"


def test_stack_starts_the_link_once() -> None:
    class CountStart(LocalGroupAgentComm):
        def start(self) -> None:
            self._starts = getattr(self, "_starts", 0) + 1
            super().start()

        def stop(self) -> None:
            self._stops = getattr(self, "_stops", 0) + 1
            super().stop()

    fabric = LocalGroupFabric(deterministic=True)
    link = CountStart(name="acme/lab/mas/a", fabric=fabric, on_request=_ack)
    stack = StackAgentComm(layers=[link, TraceContextLayer()])
    stack.start()
    stack.start()
    assert link._starts == 1
    stack.stop()
    stack.stop()
    assert link._stops == 1


async def test_sender_comes_from_the_link() -> None:
    _, (a, b) = _links(2)
    seen: list[str] = []
    inbound: list[object] = []

    def handler(task: str, **kw: Any) -> str:
        seen.append(str(kw.get("sender") or ""))
        inbound.append(inbound_send())
        return f"ack:{task}"

    b._on_request = handler
    a.session_id = "s1"
    forged = SendContext(headers={"k": "v"}, sender="forged", session="evil")
    assert (await a.asend("b", "hi", context=forged)) == "ack:hi"
    assert seen == [a.agent_id]
    assert a.agent_id == "acme/lab/mas/a"
    record = inbound[0]
    assert record is not None
    assert record.sender == a.agent_id
    assert record.session == "s1"


async def test_redaction_layer_can_drop_baggage() -> None:
    class Redact(BoundLayer):
        async def asend(self, target_agent_id: str, task: str, **kwargs: Any) -> str:
            headers, context = align_send(kwargs.get("headers"), kwargs.get("context"))
            headers.pop("baggage", None)
            kwargs["headers"] = headers
            kwargs["context"] = context
            return await super().asend(target_agent_id, task, **kwargs)

    _, (a, b, _c) = _links(3)
    stacked = StackAgentComm(layers=[a, Redact()])
    seen: list[dict[str, str]] = []

    def handler(task: str, **_kw: Any) -> str:
        seen.append(get_headers())
        return f"ack:{task}"

    b._on_request = handler
    hop = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    assert (await stacked.asend(b.agent_id, "x", headers={"traceparent": hop, "baggage": "secret=1"})) == "ack:x"
    # the stack mints a child span on the same trace
    assert seen[0]["traceparent"].split("-")[1] == hop.split("-")[1]
    assert seen[0]["traceparent"].split("-")[2] != hop.split("-")[2]
    assert "baggage" not in seen[0]


async def test_authorization_does_not_ride_the_next_send() -> None:
    _, (a, b, c) = _links(3)
    hopped: list[dict[str, str]] = []

    async def on_b(task: str, **_kw: Any) -> str:
        return await b.asend("c", f"fwd:{task}")

    def on_c(task: str, **_kw: Any) -> str:
        hopped.append(get_headers())
        return f"ack:{task}"

    b._on_request = on_b
    c._on_request = on_c
    await a.asend(
        "b", "hi", headers={"authorization": "secret", "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"}
    )
    assert "authorization" not in hopped[0]
    assert "traceparent" in hopped[0]


def test_send_context_copy_and_pickle() -> None:
    ctx = SendContext(headers={"k": "v"}, intent="task", sender="x")
    assert copy.copy(ctx).headers["k"] == "v"
    assert copy.deepcopy(ctx).headers["k"] == "v"
    loaded = pickle.loads(pickle.dumps(ctx))
    assert dict(loaded.headers) == {"k": "v"}
    with pytest.raises(TypeError):
        loaded.headers["k"] = "nope"  # type: ignore[index]


async def test_headers_are_copied_per_receiver() -> None:
    _, (a, b, c) = _links(3)
    channel = a.create_channel("room", members=["a", "b", "c"], options={})
    got: list[dict[str, str]] = []

    def on_b(msg: Envelope) -> None:
        headers = msg.headers
        with pytest.raises(TypeError):
            headers["tampered"] = "yes"  # type: ignore[index]
        got.append(get_headers())

    b.subscribe(on_b)
    c.subscribe(lambda msg: got.append(dict(msg.headers)))
    a.publish(channel, "x", headers={"k": "v"})
    assert got == [{"k": "v"}, {"k": "v"}]
    seen: list[dict[str, str]] = []
    b._on_request = lambda task, **_kw: seen.append(get_headers()) or f"ack:{task}"
    assert (await a.asend("b", "t", headers={"k": "turn"})) == "ack:t"
    assert seen == [{"k": "turn"}]
    assert get_headers() == {}


def test_capabilities_are_honest() -> None:
    _, links = _links(1)
    caps = links[0].capabilities()
    assert set(caps) == set(CAPABILITY_FLAGS)
    assert caps["unicast"] is True
    assert caps["anycast"] is True
    assert caps["group"] is True
    assert caps["ordered"] is True
    assert caps["isolation"] is True
    assert caps["reliable"] is False
    assert caps["e2e"] is False
    assert caps["persistent_groups"] is False


async def test_anycast_is_sticky_and_seedable() -> None:
    def on_request(task: str, **kw: Any) -> str:
        return str(kw["agent_id"])

    fabric = LocalGroupFabric(seed=7, deterministic=True)
    LocalGroupAgentComm(name="acme/lab/worker/i1", fabric=fabric, on_request=on_request)
    LocalGroupAgentComm(name="acme/lab/worker/i2", fabric=fabric, on_request=on_request)
    chooser = LocalGroupAgentComm(name="acme/lab/client/c", fabric=fabric, on_request=_ack)
    seen = {(await chooser.asend("acme/lab/worker", "who")) for _ in range(8)}
    assert len(seen) == 1
    fabric_b = LocalGroupFabric(seed=7, deterministic=True)
    LocalGroupAgentComm(name="acme/lab/worker/i1", fabric=fabric_b, on_request=on_request)
    LocalGroupAgentComm(name="acme/lab/worker/i2", fabric=fabric_b, on_request=on_request)
    chooser_b = LocalGroupAgentComm(name="acme/lab/client/c", fabric=fabric_b, on_request=_ack)
    assert (await chooser_b.asend("acme/lab/worker", "who")) == next(iter(seen))


async def test_namespace_isolation() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=_ack)
    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=_ack)
    other = LocalGroupAgentComm(name="other/lab/mas/a", fabric=fabric, on_request=_ack)
    LocalGroupAgentComm(name="other/lab/mas/b", fabric=fabric, on_request=_ack)
    assert (await a.asend("b", "ping")) == "ack:ping"
    with pytest.raises(AgentCommError, match="isolat"):
        await a.asend("other/lab/mas/b", "ping")
    with pytest.raises(AgentCommError, match="isolat"):
        await other.asend("acme/lab/mas/b", "ping")
    channel = a.create_channel("room", members=["a", "b"], options={})
    with pytest.raises(AgentCommError):
        other.publish(channel, "nope")


def test_moderator_only_membership_uses_full_names() -> None:
    _, links = _links(3)
    a, b, c = links
    channel = a.create_channel("room", members=["a", "b"], options={})
    assert a.name in a.members(channel)
    assert b.name in a.members(channel)
    with pytest.raises(AgentCommError, match="moderator"):
        b.invite(channel, "c")
    with pytest.raises(AgentCommError, match="moderator"):
        b.remove(channel, "a")
    with pytest.raises(AgentCommError, match="moderator"):
        b.close_channel(channel)
    a.invite(channel, "c")
    assert c.name in a.members(channel)
    a.remove(channel, "c")
    with pytest.raises(AgentCommError, match="member"):
        c.publish(channel, "nope")


def test_publish_to_checks_membership() -> None:
    _, (a, b, c) = _links(3)
    channel = a.create_channel("room", members=["a", "b"], options={})
    seen: list[str] = []
    b.subscribe(lambda msg: seen.append(msg.body))
    c.subscribe(lambda msg: seen.append("c-should-not"))
    a.publish(channel, "private", to="b")
    assert seen == [_labelled(a, "private")]
    with pytest.raises(AgentCommError, match="member"):
        a.publish(channel, "nope", to="c")


def test_sender_not_spoofable_and_fifo() -> None:
    _, links = _links(3)
    a, b, _c = links
    seen: list[dict[str, object]] = []
    b.subscribe(lambda msg: seen.append(msg))
    channel = a.create_channel("scores", members=["a", "b", "c"], options={})
    a.publish(channel, "1")
    a.publish(channel, '{"sender":"c"}')
    a.publish(channel, "3")
    assert [item.body for item in seen] == [
        _labelled(a, "1"),
        _labelled(a, '{"sender":"c"}'),
        _labelled(a, "3"),
    ]
    assert all(item.sender == a.agent_id for item in seen)


def test_inbox_overflow_is_atomic() -> None:
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    fabric = LocalGroupFabric(overflow="reject", max_message_size=8, deterministic=True)
    _, (a, b, c) = _links(3, fabric=fabric)
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(limit=1, overflow="reject"))
    for peer in (a, b, c):
        peer._host = host
        host.bind(peer.instance, "", lambda text: text)
    channel = a.create_channel("room", members=["a", "b", "c"], options={})
    a.publish(channel, "held")
    with pytest.raises(AgentCommError, match="overflow"):
        a.publish(channel, "two")
    assert [item.envelope.body for item in host.mailbox.queue._state("", b.instance).items] == [_labelled(a, "held")]
    assert [item.envelope.body for item in host.mailbox.queue._state("", c.instance).items] == [_labelled(a, "held")]
    with pytest.raises(AgentCommError, match="size"):
        a.publish(channel, "123456789")


def test_subscriber_does_not_fill_the_inbox() -> None:
    fabric = LocalGroupFabric(overflow="reject", deterministic=True)
    _, (a, b) = _links(2, fabric=fabric)
    seen: list[str] = []
    b.subscribe(lambda msg: seen.append(msg.body))
    channel = a.create_channel("room", members=["a", "b"], options={})
    for i in range(65):
        a.publish(channel, str(i))
    assert len(seen) == 65


def test_subscriber_errors_are_isolated() -> None:
    _, (a, b) = _links(2)
    order: list[str] = []

    def boom(_msg: dict[str, object]) -> None:
        order.append("boom")
        raise RuntimeError("subscriber died")

    def ok(msg: dict[str, object]) -> None:
        order.append(msg.body)

    b.subscribe(boom)
    b.subscribe(ok)
    channel = a.create_channel("room", members=["a", "b"], options={})
    a.publish(channel, "go")
    assert order == ["boom", _labelled(a, "go")]


def test_channel_name_cannot_shadow_or_leave_namespace() -> None:
    _, (a, _b) = _links(2)
    with pytest.raises(AgentCommError, match="shadow"):
        a.create_channel("a", members=["a"], options={})
    with pytest.raises(AgentCommError, match="shadow"):
        a.create_channel("acme/lab/mas/a", members=["a"], options={})
    with pytest.raises(AgentCommError, match="shadow"):
        a.create_channel("acme/lab/mas", members=["a"], options={})
    with pytest.raises(AgentCommError, match="isolat"):
        a.create_channel("other/lab/room", members=["a"], options={})
    with pytest.raises(AgentCommError):
        a.create_channel("room with space", members=["a"], options={})
    assert a.create_channel("room", members=["a", "b"], options={}) == "room"


def test_channel_name_cannot_be_an_unused_four_part_agent_name() -> None:
    _, (a, _b) = _links(2)
    with pytest.raises(AgentCommError, match="shadows an agent name"):
        a.create_channel("acme/lab/mas/nobody", members=["a"], options={})


def test_channel_name_cannot_match_a_registered_node_key() -> None:
    _, (a, _b) = _links(2)
    with pytest.raises(AgentCommError, match="shadows an agent"):
        a.create_channel(a.name, members=["a"], options={})


def test_deterministic_message_ids() -> None:
    fabric_a = LocalGroupFabric(seed=3, deterministic=True)
    _, first = _links(2, fabric=fabric_a)
    seen_a: list[str] = []
    first[1].subscribe(lambda msg: seen_a.append(msg.id))
    channel = first[0].create_channel("room", members=["a", "b"], options={})
    first[0].publish(channel, "x")
    fabric_b = LocalGroupFabric(seed=3, deterministic=True)
    _, second = _links(2, fabric=fabric_b)
    seen_b: list[str] = []
    second[1].subscribe(lambda msg: seen_b.append(msg.id))
    channel_b = second[0].create_channel("room", members=["a", "b"], options={})
    second[0].publish(channel_b, "x")
    assert seen_a == seen_b
    assert seen_a


def test_fanout_n50() -> None:
    _fabric, links = _links(50)
    members = [link.instance for link in links]
    received = {link.agent_id: 0 for link in links[1:]}
    for link in links[1:]:
        link.subscribe(lambda msg, owner=link.agent_id: received.__setitem__(owner, received[owner] + 1))
    channel = links[0].create_channel("blast", members=members, options={})
    links[0].publish(channel, "go")
    assert all(count == 1 for count in received.values())
    assert len(received) == 49


@pytest.mark.asyncio
async def test_asyncio_stress_and_asend_parity() -> None:
    _, links = _links(12)
    a, *peers = links
    replies = await asyncio.gather(*[a.asend(peer.instance, "ping") for peer in peers])
    assert replies == ["ack:ping"] * 11
    assert await a.asend("b", "z") == (await a.asend("b", "z"))


def test_drop_oldest_closed_channel_and_name_errors() -> None:
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    fabric = LocalGroupFabric(overflow="drop_oldest", deterministic=True)
    _, links = _links(2, fabric=fabric)
    a, b = links
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(limit=1, overflow="drop_oldest"))
    for peer in links:
        peer._host = host
        host.bind(peer.instance, "", lambda text: text)
    channel = a.create_channel("room", members=["a", "b"], options={})
    a.publish(channel, "1")
    a.publish(channel, "2")
    pending = [item.envelope.body for item in host.mailbox.queue._state("", b.instance).items]
    assert pending == [_labelled(a, "2")]
    a.close_channel(channel)
    with pytest.raises(AgentCommError, match="closed"):
        a.publish(channel, "late")
    with pytest.raises(AgentCommError, match="unknown"):
        a.members("no-such")
    with pytest.raises(AgentCommError, match="org/ns/service/instance"):
        LocalGroupAgentComm(name="only-two/parts", fabric=fabric)
    with pytest.raises(AgentCommError, match="duplicate"):
        LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric)
    with pytest.raises(ValueError, match="overflow"):
        LocalGroupFabric(overflow="nope")
    a.bind(b)
    a.start()
    a.start()
    a.stop()
    a.stop()
    with pytest.raises(AgentCommError, match="stopped"):
        a.start()


def test_name_rejects_empty_parts_and_illegal_characters() -> None:
    fabric = LocalGroupFabric(deterministic=True)
    for bad in ("", "//a/b/c", "acme//lab/mas/a", "/acme/lab/mas/a", "acme/lab/mas/a/", "acme/lab/mas/a b"):
        with pytest.raises(AgentCommError):
            LocalGroupAgentComm(name=bad, fabric=fabric)
    with pytest.raises(AgentCommError, match="org/ns"):
        namespace_of(("only",))


async def test_headers_reject_newline_and_oversize() -> None:
    _, (a, _b) = _links(2)
    with pytest.raises(AgentCommError, match="control"):
        await a.asend("b", "t", headers={"k": "v\n"})
    with pytest.raises(AgentCommError, match="too many"):
        await a.asend("b", "t", headers={f"h{i}": "v" for i in range(MAX_HEADER_COUNT + 1)})
    with pytest.raises(AgentCommError, match="too long"):
        await a.asend("b", "t", headers={"k": "x" * (MAX_HEADER_VALUE + 1)})
    with pytest.raises(AgentCommError, match="mapping"):
        validate_headers(["not", "a", "mapping"])  # type: ignore[arg-type]
    with pytest.raises(AgentCommError, match="must be strings"):
        validate_headers({"k": 1})  # type: ignore[dict-item]


def test_channel_history_is_bounded() -> None:
    fabric = LocalGroupFabric(history_limit=1, overflow="reject", deterministic=True)
    _, (a, _b) = _links(2, fabric=fabric)
    channel = a.create_channel("room", members=["a", "b"], options={})
    a.publish(channel, "one")
    with pytest.raises(AgentCommError, match="history"):
        a.publish(channel, "two")
    fabric_drop = LocalGroupFabric(history_limit=1, overflow="drop_oldest", deterministic=True)
    _, (c, _d) = _links(2, fabric=fabric_drop, prefix="acme/lab/other")
    room = c.create_channel("room", members=["a", "b"], options={})
    c.publish(room, "keep-me")
    c.publish(room, "newer")
    assert fabric_drop.channels[f"{c.namespace}/{room}"].history[-1].body == _labelled(c, "newer")


async def test_ambiguous_names_existing_channel_and_private_fabric() -> None:
    fabric = LocalGroupFabric(deterministic=True)
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=_ack)
    LocalGroupAgentComm(name="acme/lab/other/a", fabric=fabric, on_request=_ack)
    with pytest.raises(AgentCommError, match="ambiguous"):
        await a.asend("a", "x")
    channel = a.create_channel("room", members=["acme/lab/mas/a"], options={})
    assert a.create_channel("room", members=["a"], options={}) == "room"
    with pytest.raises(AgentCommError, match="no peer"):
        a.publish(channel, "loop", to=a.name)
    a.invite(channel, "acme/lab/mas/nobody")
    with pytest.raises(AgentCommError, match="unsupported"):
        a.invite(channel, "acme/lab")
    with pytest.raises(AgentCommError, match="no peer"):
        await a.asend("acme/lab/missing", "who")
    solo = LocalGroupAgentComm(name="acme/lab/empty/x", on_request=_ack)
    with pytest.raises(AgentCommError, match="no peer"):
        await solo.asend("a", "x")
    a.close_channel("room")
    assert a.create_channel("room", members=["acme/lab/mas/a"], options={}) == "room"


def test_create_channel_raises_if_another_moderator_owns_it() -> None:
    _, (a, b) = _links(2)
    a.create_channel("room", members=["a", "b"], options={})
    with pytest.raises(AgentCommError, match="already exists"):
        b.create_channel("room", members=["b"], options={})
    with pytest.raises(AgentCommError, match="not supported"):
        a.create_channel("other", members=["a"], options={"ttl": 1})


def test_stop_removes_moderated_channels() -> None:
    fabric, (a, _b) = _links(2)
    a.create_channel("room", members=["a", "b"], options={})
    a.stop()
    again = LocalGroupAgentComm(name=a.name, fabric=fabric, on_request=_ack)
    with pytest.raises(AgentCommError, match="unknown"):
        again.members("room")
    assert again.create_channel("room", members=["a"], options={}) == "room"


def test_history_records_before_subscriber_reply() -> None:
    _, (a, b) = _links(2)
    channel = a.create_channel("room", members=["a", "b"], options={})

    def reply(msg: dict[str, object]) -> None:
        if msg.body == _labelled(b, "first"):
            b.publish(channel, "reply")

    a.subscribe(reply)
    b.publish(channel, "first")
    key = f"{a.namespace}/{channel}"
    assert [item.body for item in fabric_history(a, key)] == [
        _labelled(b, "first"),
        _labelled(b, "reply"),
    ]


def fabric_history(link: LocalGroupAgentComm, key: str):
    return link.fabric.channels[key].history


async def test_none_task_is_an_agent_comm_error() -> None:
    _, (a, _b) = _links(2)
    with pytest.raises(AgentCommError, match="string"):
        await a.asend("b", None)  # type: ignore[arg-type]


async def test_missing_peer_and_anycast_isolation() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=_ack)
    LocalGroupAgentComm(name="other/lab/worker/i1", fabric=fabric, on_request=_ack)
    with pytest.raises(AgentCommError, match="isolat"):
        await a.asend("other/lab/worker", "who")
    with pytest.raises(AgentCommError, match="isolat"):
        await a.asend("other/lab/mas/b", "x")
    with pytest.raises(AgentCommError, match="isolat"):
        a.invite(a.create_channel("room", members=["a"], options={}), "other/lab/mas/x")
    with pytest.raises(AgentCommError, match="unsupported name"):
        await a.asend("acme/lab", "x")
    ghost = a.create_channel("ghost", members=["a", "nobody"], options={})
    a.publish(ghost, "skip-missing")


async def test_local_agent_comm_stays_the_session_bus() -> None:
    async def run_turn(target: str, task: str, *_args: object) -> str:
        del target
        return f"bus:{task}"

    local = LocalAgentComm(run_turn)
    assert (await local.asend("peer", "x")) == "bus:x"
    assert not hasattr(local, "create_channel")
    assert not hasattr(local, "publish")


async def test_a_local_group_stack_runs_the_turn_with_the_short_id() -> None:
    from mas.library.standard.lib.stack import StackHandle

    seen: list[str] = []

    async def run_turn(agent_id: str, task: str, *_args: object) -> str:
        seen.append(agent_id)
        return f"ok:{agent_id}:{task}"

    stack = StackHandle("room", [{"type": "local-group", "params": {"identity": "acme/lab/mas"}}], run_turn)
    stack.link("moderator")
    stack.link("schedule_agent")
    try:
        result = await stack.link("moderator").asend("schedule_agent", "quote")
        assert result == "ok:schedule_agent:quote"
        assert seen == ["schedule_agent"]
    finally:
        stack.close()


async def test_two_peers_without_a_host_share_one_inbox() -> None:
    fabric = LocalGroupFabric(deterministic=True)

    def run(_agent: str, text: str, *_args: object) -> str:
        return text

    a = LocalGroupAgentComm(run, name="acme/lab/mas/a", fabric=fabric)
    b = LocalGroupAgentComm(run, name="acme/lab/mas/b", fabric=fabric)
    assert (await a.asend("b", "hi")) == "hi"
    assert (await b.asend("a", "yo")) == "yo"
    channel = a.create_channel("room", members=["a", "b"])
    a.publish(channel, "x")
    b.publish(channel, "y")
    assert a._host is not None
    assert a._host is b._host
    assert a._host is fabric.host


async def test_two_fabrics_do_not_share_an_inbox() -> None:
    def run(_agent: str, text: str, *_args: object) -> str:
        return text

    a = LocalGroupAgentComm(run, name="acme/lab/mas/a")
    a2 = LocalGroupAgentComm(run, name="acme/lab/mas/a2", fabric=a.fabric)
    b = LocalGroupAgentComm(run, name="acme/lab/mas/b")
    b2 = LocalGroupAgentComm(run, name="acme/lab/mas/b2", fabric=b.fabric)
    assert (await a.asend("a2", "x")) == "x"
    assert (await b.asend("b2", "y")) == "y"
    assert a.fabric.host is not None
    assert b.fabric.host is not None
    assert a.fabric.host is not b.fabric.host
    assert a2._host is a.fabric.host
    assert b2._host is b.fabric.host


async def test_two_stack_links_share_one_inbox() -> None:
    from mas.library.standard.lib.stack import StackHandle

    async def run_turn(agent_id: str, task: str, *_args: object) -> str:
        return f"{agent_id}:{task}"

    stack = StackHandle("room", [{"type": "local-group", "params": {"identity": "acme/lab/mas"}}], run_turn)
    try:
        a, b = stack.link("a"), stack.link("b")
        assert await a.asend("b", "hi") == "b:hi"
        assert await b.asend("a", "yo") == "a:yo"
        assert a._layers[0].link._host is b._layers[0].link._host
    finally:
        stack.close()


def test_a_local_group_stack_shares_one_fabric_and_closes_it() -> None:
    from mas.library.standard.lib.stack import StackHandle

    stack = StackHandle("room", [{"type": "local-group", "params": {"identity": "acme/lab/mas", "history_limit": 3}}])
    a, b = stack.link("a"), stack.link("b")
    fabric = a._layers[0].link.fabric
    assert fabric is b._layers[0].link.fabric
    assert fabric.history_limit == 3
    assert sorted(fabric.nodes) == ["acme/lab/mas/a", "acme/lab/mas/b"]
    stack.close()
    assert fabric.nodes == {}


def test_a_reply_wait_has_no_bound_unless_reply_timeout_s_is_set() -> None:
    # kills: the old 120 s default coming back
    fabric = LocalGroupFabric()
    assert LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric).reply_timeout_s is None
    assert LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, reply_timeout_s=3).reply_timeout_s == 3.0


async def test_a_resend_with_the_same_message_id_is_answered_once_without_a_new_turn() -> None:
    # Kills: a resend delivered again to the handler, which answers it anew.
    fabric = LocalGroupFabric()
    calls: list[str] = []

    async def handler(task: str, **_kw: Any) -> str:
        calls.append(task)
        return f"ack {len(calls)}"

    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=handler)
    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=handler)
    first = await a.asend("b", "one", context=SendContext(message_id="m-1"))
    again = await a.asend("b", "two", context=SendContext(message_id="m-1"))
    assert again == first and len(calls) == 1
    assert await a.asend("b", "three", context=SendContext(message_id="m-2")) != first


async def test_a_cancelled_first_run_does_not_cancel_the_duplicates_waiting_for_it() -> None:
    # kills: CancelledError of the first run delivered to every concurrent duplicate waiter
    import asyncio

    from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric

    comm = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=LocalGroupFabric())
    started, calls = asyncio.Event(), []

    async def slow() -> str:
        calls.append("first")
        started.set()
        await asyncio.sleep(30)
        return "never"

    async def retry() -> str:
        calls.append("retry")
        return "answer"

    key = ("s", "x", "m1")
    first = asyncio.ensure_future(comm._once(key, slow))
    await started.wait()
    waiter = asyncio.ensure_future(comm._once(key, retry))
    await asyncio.sleep(0.01)
    first.cancel()
    assert await asyncio.wait_for(waiter, 5) == "answer"
    assert calls == ["first", "retry"]
    assert await comm._once(key, slow) == "answer"  # the retry's answer is what a resend now gets


async def test_a_cancelled_waiter_does_not_cancel_the_run_the_others_wait_for() -> None:
    import asyncio

    from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric

    comm = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=LocalGroupFabric())
    gate = asyncio.Event()

    async def run() -> str:
        await gate.wait()
        return "done"

    key = ("s", "x", "m2")
    first = asyncio.ensure_future(comm._once(key, run))
    await asyncio.sleep(0.01)
    w1 = asyncio.ensure_future(comm._once(key, run))
    w2 = asyncio.ensure_future(comm._once(key, run))
    await asyncio.sleep(0.01)
    w1.cancel()
    gate.set()
    assert await first == "done" and await w2 == "done"
