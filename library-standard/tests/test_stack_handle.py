#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""StackHandle: one stack per local agent, shared services once, closed last, names from the layer."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.lib.stack import Envelope, Layer, StackError, StackHandle
from mas.library.standard.lib.stack.handle import agent_id_refusal, normalize_layers
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

EVENTS: list[str] = []


class Service:
    def __init__(self, params: dict[str, Any]) -> None:
        self.params = params
        self.started = 0
        self.closed = 0

    def start(self) -> None:
        self.started += 1
        EVENTS.append("service.start")

    def close(self) -> None:
        self.closed += 1
        EVENTS.append("service.close")


class Wire(Layer):
    """A transport with a shared service; replies with its own name."""

    needs_lower = False
    made: list[Service] = []

    @classmethod
    def shared_service(cls, params: dict[str, Any]) -> Service:
        service = Service(dict(params))
        cls.made.append(service)
        return service

    @classmethod
    def agent_name(cls, params: dict[str, Any], agent_id: str) -> str:
        if agent_id == "bad":
            raise ValueError("no such name")
        return f"{params.get('prefix', 'wire')}/{agent_id}"

    @classmethod
    def check_agent_id(cls, params: dict[str, Any], agent_id: str) -> None:
        if "." in agent_id:
            raise AgentCommError(f"wire ids hold no dot: {agent_id!r}")

    def __init__(self, *, name: str, service: Service, run_turn: Any = None, agent_id: str = "") -> None:
        super().__init__()
        self.name = name
        self.service = service
        self.run_turn = run_turn
        self.agent_id = agent_id

    def start(self) -> None:
        EVENTS.append(f"{self.agent_id}.start")

    def stop(self) -> None:
        EVENTS.append(f"{self.agent_id}.stop")

    async def asend(self, envelope: Envelope) -> Any:
        return f"{self.name}->{envelope.meta['target']}:{envelope.payload}"


class Plain(Layer):
    """A transport with no shared service; takes every param it is given."""

    needs_lower = False

    def __init__(self, *, flavour: str = "plain", name: str = "") -> None:
        super().__init__()
        self.flavour = flavour
        self.name = name

    async def asend(self, envelope: Envelope) -> Any:
        return f"{self.flavour}:{envelope.payload}"


class Upper(Layer):
    """Not a transport: needs a layer below."""

    async def asend(self, envelope: Envelope) -> Any:
        return "upper:" + str(await super().asend(envelope))


class Seal(Upper):
    """A second layer that is not a transport."""


class Registry:
    """Resolves ids to the classes above, the way the plugin registry does."""

    classes = {"wire": Wire, "plain": Plain, "upper": Upper, "seal": Seal}

    def resolve_spec(self, kind: str, binding: dict[str, Any]) -> Any:
        if kind == "layer" and binding["type"] != "upper":
            raise KeyError(binding["type"])
        cls = self.classes.get(binding["type"])
        if cls is None:
            raise KeyError(binding["type"])
        return SimpleNamespace(load_class=lambda: cls)


@pytest.fixture(autouse=True)
def _reset() -> None:
    EVENTS.clear()
    Wire.made.clear()


def _layer(name: str, **params: Any) -> dict[str, Any]:
    return {"type": name, "params": params}


def _handle(layers: list[Any] | None = None, run_turn: Any = None) -> StackHandle:
    return StackHandle(
        "desk",
        layers or [_layer("wire", url="x", prefix="acme/lab/mas"), _layer("upper")],
        run_turn,
        registry=Registry(),
    )


def test_layers_are_normalized_to_type_and_params() -> None:
    assert normalize_layers([{"type": "wire", "params": None}]) == [{"type": "wire", "params": {}}]
    assert normalize_layers([{"type": " wire ", "params": {"url": "x"}}]) == [{"type": "wire", "params": {"url": "x"}}]


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([], "at least one layer"),
        (None, "at least one layer"),
        ("wire", "at least one layer"),
        ([{"type": ""}], "cannot be empty"),
        (["wire"], "a {type, params} map"),
        ([{"type": "wire", "extra": 1}], "unknown keys"),
        ([{"type": "wire", "params": [1]}], "params must be a map"),
    ],
)
def test_bad_layer_entries_are_refused(entries: Any, message: str) -> None:
    with pytest.raises(StackError, match=message):
        normalize_layers(entries)


def test_construction_checks_layers_and_transport() -> None:
    with pytest.raises(StackError, match=r"layer 1 \('plain'\) is a transport; only the first layer can be one"):
        StackHandle("s", [_layer("wire"), _layer("plain")], registry=Registry())
    with pytest.raises(StackError, match="unknown layer 'nope'"):
        StackHandle("s", [_layer("nope")], registry=Registry())
    with pytest.raises(StackError, match="the first layer must be a transport; 'upper'"):
        StackHandle("s", [_layer("upper"), _layer("plain")], registry=Registry())
    assert EVENTS == []  # nothing started


async def test_each_agent_gets_its_own_started_stack_and_identity() -> None:
    handle = _handle()
    a = handle.link("buyer")
    b = handle.link("seller")
    assert a is not b
    assert a is handle.link("buyer")  # cached
    assert (await a.asend("seller", "quote")) == "upper:acme/lab/mas/buyer->seller:quote"
    assert (await b.asend("buyer", "offer")) == "upper:acme/lab/mas/seller->buyer:offer"
    wire_a = a._layers[0]
    assert (wire_a.name, wire_a.agent_id) == ("acme/lab/mas/buyer", "buyer")
    assert a._layers[1] is not b._layers[1]
    assert a.fabric_id == b.fabric_id == handle.fabric_id
    assert handle.plugin_id == "wire"
    assert EVENTS == ["service.start", "buyer.start", "seller.start"]


def test_the_shared_service_is_created_once_and_closed_last() -> None:
    handle = _handle()
    handle.start()
    handle.start()
    handle.link("buyer")
    handle.link("seller")
    assert len(Wire.made) == 1
    service = Wire.made[0]
    assert service.params == {"url": "x", "prefix": "acme/lab/mas"}
    assert service.started == 1
    assert handle.link("buyer")._layers[0].service is service
    handle.close()
    assert EVENTS[-3:] == ["buyer.stop", "seller.stop", "service.close"]
    assert service.closed == 1


def test_close_is_idempotent_and_a_closed_handle_does_not_restart() -> None:
    handle = _handle()
    handle.link("buyer")
    handle.close()
    handle.close()
    assert Wire.made[0].closed == 1
    with pytest.raises(StackError, match="closed"):
        handle.link("buyer")


def test_a_failing_link_stop_still_closes_the_service() -> None:
    handle = _handle()
    comm = handle.link("buyer")

    def boom() -> None:
        raise RuntimeError("stop failed")

    comm.stop = boom
    with pytest.raises(RuntimeError, match="stop failed"):
        handle.close()
    assert Wire.made[0].closed == 1


async def test_run_turn_is_called_with_the_agent_id() -> None:
    seen: list[tuple[str, str]] = []

    async def run_turn(agent_id: str, task: str, *_args: object) -> str:
        seen.append((agent_id, task))
        return "ok"

    handle = _handle(run_turn=run_turn)
    turn = handle.link("buyer")._layers[0].run_turn
    assert await turn("acme/lab/mas/buyer", "hi", 0, "", "") == "ok"
    override = handle.link("seller", run_turn=lambda agent_id, task, *_: asyncio.sleep(0, f"own:{agent_id}"))
    assert await override._layers[0].run_turn("whatever", "x") == "own:seller"
    assert seen == [("buyer", "hi")]


def test_the_name_comes_from_the_layer_class_or_is_the_agent_id() -> None:
    handle = _handle()
    assert handle.agent_name("buyer") == "acme/lab/mas/buyer"
    with pytest.raises(StackError, match="no such name"):
        handle.agent_name("bad")
    with pytest.raises(StackError, match="cannot be empty"):
        handle.agent_name("")
    plain = StackHandle("s", [_layer("plain")], registry=Registry())
    assert plain.agent_name("buyer") == "buyer"
    assert plain.link("buyer")._layers[0].name == "buyer"


def test_a_layer_says_which_agent_ids_it_refuses() -> None:
    params = {"prefix": "w"}
    assert agent_id_refusal(Wire, params, "buyer") == ""
    assert agent_id_refusal(Wire, params, "bad") == "no such name"  # agent_name refuses
    assert agent_id_refusal(Wire, params, "a.b") == "wire ids hold no dot: 'a.b'"  # check_agent_id refuses
    assert agent_id_refusal(Wire, params, " ") == "an agent id cannot be empty"
    assert agent_id_refusal(Plain, {}, "a.b") == ""  # a layer with neither takes any id


async def test_a_layer_without_a_service_takes_every_param() -> None:
    handle = StackHandle("s", [_layer("plain", flavour="x")], registry=Registry())
    assert (await handle.link("a").asend("b", "hi")) == "x:hi"
    bad = StackHandle("s", [_layer("plain", typo=1)], registry=Registry())
    with pytest.raises(StackError, match="layer 'plain'"):
        bad.link("a")


def test_a_failed_service_start_closes_the_services_already_started() -> None:
    class Broken(Service):
        def start(self) -> None:
            raise RuntimeError("node down")

    class Second(Upper):
        @classmethod
        def shared_service(cls, params: dict[str, Any]) -> Service:
            return Broken(params)

    Registry.classes["second"] = Second
    try:
        handle = StackHandle("s", [_layer("wire"), _layer("second")], registry=Registry())
        with pytest.raises(RuntimeError, match="node down"):
            handle.start()
        assert Wire.made[0].closed == 1
    finally:
        del Registry.classes["second"]


async def test_real_registry_resolves_local_group_with_its_identity() -> None:
    handle = StackHandle(
        "room",
        [_layer("local-group", identity="acme/lab/mas")],
        run_turn=lambda agent, task, *_: asyncio.sleep(0, f"{agent}:{task}"),
    )
    a = handle.link("a")
    handle.link("b")
    assert a._layers[0].link.name == "acme/lab/mas/a"
    assert (await a.asend("b", "x")) == "b:x"
    handle.close()
    with pytest.raises(StackError, match="three-part"):
        StackHandle("room", [_layer("local-group", identity="acme/lab")]).link("a")


def test_a_class_that_declares_no_hook_is_a_plain_chain_member() -> None:
    from mas.library.standard.lib.stack.handle import agent_id_refusal, agent_name, is_direct_link, listen_refusal
    from mas.library.standard.plugins.agentcomm.local import LocalAgentComm

    assert agent_name(LocalAgentComm, {}, "triage") == "triage"
    assert agent_id_refusal(LocalAgentComm, {}, "any.thing") == ""
    assert listen_refusal([LocalAgentComm]) == ""
    assert is_direct_link(LocalAgentComm)  # no ChainMember hooks: one agent at its own address


def test_a_failing_link_stop_and_a_failing_service_close_raise_the_link_error() -> None:
    handle = _handle()
    comm = handle.link("buyer")

    def stop_fails() -> None:
        raise RuntimeError("stop failed")

    def close_fails() -> None:
        raise RuntimeError("close failed")

    comm.stop = stop_fails
    Wire.made[0].close = close_fails  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="stop failed"):
        handle.close()


def test_a_layer_that_fails_to_start_leaves_no_layer_of_the_stack_running() -> None:
    class Refuses(Upper):
        def start(self) -> None:
            raise RuntimeError("cannot start")

    class _Registry(Registry):
        classes = {**Registry.classes, "upper": Refuses}

    handle = StackHandle("desk", [_layer("wire", url="x"), _layer("upper")], registry=_Registry())
    with pytest.raises(RuntimeError, match="cannot start"):
        handle.link("buyer")
    assert EVENTS == ["service.start", "buyer.start", "buyer.stop"]
    handle.close()
    assert EVENTS[-1] == "service.close"


def test_a_connect_only_link_does_not_serve_the_protocol_layer() -> None:
    class Protocol(Upper):
        served = 0

        def serve(self, handler: Any) -> Any:
            type(self).served += 1
            return handler

    Registry.classes["proto"] = Protocol
    try:
        Protocol.served = 0
        connect_only = StackHandle("s", [_layer("wire"), _layer("proto")], registry=Registry())
        connect_only.link("buyer")
        assert Protocol.served == 0
        connect_only.close()
        listening = StackHandle(
            "s",
            [_layer("wire"), _layer("proto")],
            run_turn=lambda *_a: "ok",
            registry=Registry(),
        )
        listening.link("buyer")
        assert Protocol.served == 1
        listening.close()
    finally:
        del Registry.classes["proto"]


async def test_the_inbound_chain_calls_the_turn_of_the_agent_it_serves() -> None:
    from mas.library.standard.lib.stack.agent_comm import turn_handler

    handler = turn_handler(lambda agent_id, task, *args: f"{agent_id}:{task}:{args}", "billing")
    reply = await handler(
        Envelope(payload="refund", meta={"correlation_id": 3, "caller_call_id": "c", "context_id": "x"})
    )
    assert reply == "billing:refund:(3, 'c', 'x')"


def test_a_stack_refuses_a_layer_whose_need_is_not_below_it(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    compose = importlib.import_module("mas.runtime.layers.compose")
    rows = {"seal": {"provides": ["sealing"], "priority": 5}, "upper": {"requires_below": ["sealing"], "priority": 10}}
    monkeypatch.setattr(compose, "_layer_class", lambda name: None)
    monkeypatch.setattr(compose, "_layer_entry_attributes", lambda name: rows.get(name, {}))
    stack = [_layer("wire"), _layer("seal"), _layer("upper")]
    assert _handle(stack).layers[-1]["type"] == "upper"  # upper (10) is outside seal (5), which provides it
    rows["seal"]["priority"] = 50  # seal moves above upper: the need is no longer met
    with pytest.raises(StackError, match=r"'upper' needs a layer that provides 'sealing' below it"):
        _handle(stack)
    with pytest.raises(StackError, match="'upper' needs"):
        _handle([_layer("wire"), _layer("upper")])


def test_check_order_and_advise_work_on_plain_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from mas.library.standard.lib.stack.handle import advise, check_order

    compose = importlib.import_module("mas.runtime.layers.compose")
    rows = {"seal": {"provides": ["sealing"], "priority": 5}, "upper": {"requires_below": ["sealing"], "priority": 10}}
    monkeypatch.setattr(compose, "_layer_class", lambda name: None)
    monkeypatch.setattr(compose, "_layer_entry_attributes", lambda name: rows.get(name, {}))
    layers = [_layer("wire"), _layer("seal"), _layer("upper")]
    check_order(layers, [Wire, Plain, Upper])
    assert advise(layers, [Wire, Plain, Upper]) == []
    with pytest.raises(StackError, match="'upper' needs"):
        check_order([_layer("wire"), _layer("upper")], [Wire, Upper])
