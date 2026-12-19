#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Carried state over A2A: the binding puts the contract's pieces in A2A's own places and adds nothing else.

Two harnesses talk here through the real client link and the real inbound layer, with a mock only for the HTTP call.
The contract itself is proved by the kit; these tests prove that the A2A binding keeps what the contract needs."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from a2a.auth.user import User
from a2a.helpers import new_text_message
from a2a.server.context import ServerCallContext
from a2a.types.a2a_pb2 import Role
from library_ioa.plugins.a2a import carried_state as cs
from library_ioa.plugins.a2a.agent_comm import A2AAgentComm
from library_ioa.plugins.a2a.layer import A2ALayer
from mas.library.standard.lib.comm.capabilities import capability_problems, read_capabilities
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.lib.stack.agent_comm import turn_handler
from mas.runtime.boundary.agentcomm.carried import (
    CarriedRefusal,
    Declaration,
    Field,
    Offer,
    Sender,
)
from mas.runtime.machines import spec
from mas.runtime.machines.carry import Carrier, send_carried
from mas.testkit.mocks.carried_signing import HmacSigner, HmacVerifier

BUDGET = Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml"
KEY = b"planner-and-researcher"
DECL = Declaration((Field("budget.slice", "nat", max=1000),), ("HS256",), signing_required=True)
CARD = {"capabilities": {"extensions": [cs.card_extension(DECL)]}}


def link(*, carried_state: bool = True, card: Any = CARD) -> tuple[A2AAgentComm, Mock]:
    plugin = A2AAgentComm.__new__(A2AAgentComm)
    plugin.carried_state = carried_state
    plugin.signed_only = True
    plugin.services = {}
    plugin.agent_id = "planner"
    client = Mock()
    client.asend_message = AsyncMock(return_value={"status": "completed", "result": "ok"})
    client.aget_agent_card = AsyncMock(return_value=card)
    plugin._client = client
    return plugin, client


def planner() -> Carrier:
    carrier = Carrier(spec.load_file(BUDGET), total=900, slice_size=300)
    carrier.state = carrier.machine.run(carrier.state, "fund", carrier.machine.params_for(total=900))[0]
    return carrier


def held(carrier: Carrier) -> int:
    return int(carrier.machine.env(carrier.state)["held"])


def code_of(err: pytest.ExceptionInfo[CarriedRefusal]) -> str:
    return err.value.code


# ---- where the pieces go (pure) -----------------------------------------------------------------------------------


def test_the_card_entry_round_trips_what_a_receiver_takes() -> None:
    decl = Declaration(
        (
            Field("budget.slice", "nat", max=10, required=True),
            Field("badge.who", "symbol", values=("a",), unverified=True),
        ),
        ("EdDSA",),
        True,
    )
    entry = cs.card_extension(decl, required=True)
    assert entry["uri"] == cs.EXTENSION_URI and entry["required"] is True
    assert cs.declaration_from_card({"capabilities": {"extensions": [entry]}}) == decl
    assert cs.declaration_from_card({"capabilities": {"extensions": [{"uri": "x"}, "junk"]}}) is None
    assert cs.declaration_from_card({}) is None


def test_the_extension_is_activated_by_the_header_only() -> None:
    assert cs.activated({"A2A-Extensions": f"https://other/x, {cs.EXTENSION_URI}"})
    assert cs.activated(cs.activation_header())
    assert not cs.activated({"a2a-extensions": "https://other/x"}) and not cs.activated({})


def test_keys_without_the_header_or_without_fields_are_refused_and_no_keys_is_no_carried_state() -> None:
    assert cs.bag_from_metadata({"mas.correlation_id": "1"}, {}) == {}
    with pytest.raises(CarriedRefusal) as raised:
        cs.bag_from_metadata({cs.FIELDS_KEY: {"budget.slice": 1}, cs.SIGNATURE_KEY: "{}"}, {})
    assert code_of(raised) == "carried.unnegotiated"
    with pytest.raises(CarriedRefusal) as raised:
        cs.bag_from_metadata({cs.FIELDS_KEY: {"budget.slice": 1}}, cs.activation_header())
    assert code_of(raised) == "carried.unnegotiated"
    assert cs.offer_from_metadata({}) is None
    assert cs.offer_from_metadata({cs.OFFER_KEY: {"names": ["b", "a"], "alg": "HS256"}}) == Offer(("a", "b"), "HS256")


def test_negotiation_from_a_card_settles_what_the_receiver_would_and_refuses_what_it_cannot() -> None:
    assert cs.profile_from_card(DECL, Offer(("budget.slice", "audit.who"), "HS256")).names == ("budget.slice",)
    with pytest.raises(CarriedRefusal) as raised:
        cs.profile_from_card(None, Offer(("budget.slice",), "HS256"))
    assert code_of(raised) == "carried.unsupported"
    with pytest.raises(CarriedRefusal) as raised:
        cs.profile_from_card(DECL, Offer(("budget.slice",), "RS999"))
    assert code_of(raised) == "carried.unsupported"


# ---- the link: it claims carried state only when the deployment says so ----------------------------------------------


def test_the_a2a_link_claims_nothing_by_default_and_both_flags_when_the_deployment_says_so() -> None:
    assert read_capabilities(A2AAgentComm)["carries"] is False
    assert read_capabilities(A2AAgentComm, params={"carried_state": True}) == {
        **read_capabilities(A2AAgentComm),
        "carries": True,
        "negotiate": True,
    }
    on, _ = link()
    off, _ = link(carried_state=False)
    assert capability_problems(on.capabilities()) == [] and off.capabilities()["negotiate"] is False


async def test_a_link_not_set_up_for_it_refuses_to_negotiate_or_send_carried_state() -> None:
    off, client = link(carried_state=False)
    with pytest.raises(CarriedRefusal) as raised:
        await off.anegotiate("researcher", "planner", Offer(("budget.slice",), "HS256"))
    assert code_of(raised) == "carried.unsupported"
    with pytest.raises(CarriedRefusal):
        await send_carried(planner(), off, "researcher", "t", sender=Sender("planner", HmacSigner("k", KEY)))
    client.asend_message.assert_not_called()


async def test_a_peer_card_that_cannot_be_read_or_lists_no_extension_is_a_refusal() -> None:
    plain, _ = link(card={"capabilities": {}})
    with pytest.raises(CarriedRefusal) as raised:
        await plain.anegotiate("researcher", "planner", Offer(("budget.slice",), "HS256"))
    assert code_of(raised) == "carried.unsupported"
    broken, client = link()
    client.aget_agent_card = AsyncMock(side_effect=OSError("down"))
    with pytest.raises(CarriedRefusal):
        await broken.anegotiate("researcher", "planner", Offer(("budget.slice",), "HS256"))


# ---- two harnesses, end to end ------------------------------------------------------------------------------------


class _Caller(User):
    """The caller a transport verified."""

    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


class World:
    """A planner's A2A link on one side, a researcher's inbound layer and inbox on the other."""

    def __init__(self, *, trusted_verifier: bool = True) -> None:
        self.link, self.client = link()
        self.host = ReceiveHost(SessionTurnMailbox(), open_sessions={"session"})
        self.turns: list[str] = []
        self.host.bind("researcher", "session", lambda text: self.turns.append(text) or "done")
        self.researcher = Carrier(spec.load_file(BUDGET), slice=0)
        verifier = HmacVerifier({"planner-key": ("planner", KEY)})
        self.host.bind_carrier("researcher", self.researcher, verifier=verifier, algorithms=("HS256",), trusted=False)
        self.layer = A2ALayer()
        self.layer.serve(turn_handler(lambda *_a, **_k: "unused", "researcher", self.host))
        self.sender = Sender("planner", HmacSigner("planner-key", KEY))
        self.planner = planner()

    async def send(self) -> Any:
        return await send_carried(self.planner, self.link, "researcher", "look into it", sender=self.sender)

    def wire(self) -> tuple[dict[str, Any], dict[str, str]]:
        """What the client put on the wire: the message metadata and the HTTP headers."""
        call = self.client.asend_message.await_args
        return dict(call.kwargs["metadata"]), dict(call.kwargs["headers"])

    async def deliver(self, metadata: dict[str, Any], headers: dict[str, str], *, caller: str = "planner") -> str:
        message = new_text_message("look into it", role=Role.ROLE_USER)
        message.metadata.update(metadata)
        user = _Caller(caller)
        call_context = ServerCallContext(user=user, state={"headers": headers})
        context = SimpleNamespace(
            message=message, context_id="c1", task_id="t1", current_task=None, call_context=call_context
        )
        return str(await self.layer._turn("look into it", context))


async def test_a_signed_negotiated_slice_crosses_two_harnesses_and_the_budget_is_conserved() -> None:
    world = World()
    await world.send()
    metadata, headers = world.wire()
    assert cs.activated(headers) and {cs.OFFER_KEY, cs.FIELDS_KEY, cs.SIGNATURE_KEY} <= set(metadata)
    assert metadata[cs.FIELDS_KEY] == {"budget.slice": 300}
    assert await world.deliver(metadata, headers) == "done"
    assert held(world.researcher) == 300 and held(world.planner) == 600  # 900 in all, none created or lost
    assert world.turns == ["look into it"]


async def test_the_receiver_refuses_what_the_binding_must_never_let_through() -> None:
    world = World()
    await world.send()
    metadata, headers = world.wire()

    async def refused(meta: dict[str, Any], hdrs: dict[str, str], caller: str = "planner") -> str:
        with pytest.raises(CarriedRefusal) as raised:
            await world.deliver(meta, hdrs, caller=caller)
        return raised.value.code

    no_header = {k: v for k, v in headers.items() if k.lower() != cs.EXTENSIONS_HEADER}
    assert await refused(metadata, no_header) == "carried.unnegotiated"  # keys without activation
    tampered = {**metadata, cs.FIELDS_KEY: {"budget.slice": 999}}
    assert await refused(tampered, headers) == "carried.untrusted"  # fields edited after signing
    assert await refused(metadata, headers, caller="mallory") == "carried.untrusted"  # not the signer's identity
    unsigned = {**metadata, cs.SIGNATURE_KEY: metadata[cs.SIGNATURE_KEY].replace('"signature":"', '"signature":"AA')}
    assert await refused(unsigned, headers) == "carried.untrusted"  # a bad signature
    assert held(world.researcher) == 0 and world.turns == []  # nothing changed, no turn ran
    assert await world.deliver(metadata, headers) == "done"  # and the genuine message still goes
    assert await refused(metadata, headers) == "carried.untrusted"  # once only: a replay is refused


async def test_a_message_without_carried_state_is_an_ordinary_a2a_message() -> None:
    world = World()
    assert await world.deliver({"mas.correlation_id": "1"}, {}) == "done"
    assert held(world.researcher) == 0


def test_a_struct_number_comes_back_as_the_whole_number_that_was_sent() -> None:
    bag = cs.bag_from_metadata(
        {cs.FIELDS_KEY: {"a": 300.0, "b": 1.5, "c": "x"}, cs.SIGNATURE_KEY: "{}"}, cs.activation_header()
    )
    assert bag["a"] == 300 and isinstance(bag["a"], int) and bag["b"] == 1.5 and bag["c"] == "x"


async def test_the_send_itself_refuses_carried_state_on_a_link_not_set_up_for_it() -> None:
    off, client = link(carried_state=False)
    context = SimpleNamespace(
        intent="task",
        headers={},
        metadata={},
        service="",
        session_hook=None,
        message_id="",
        carried={"budget.slice": 1},
    )
    with pytest.raises(CarriedRefusal) as raised:
        await off.asend("researcher", "t", context=context)
    assert code_of(raised) == "carried.unsupported"
    client.asend_message.assert_not_called()


async def test_the_link_sends_carried_state_only_on_a_signed_hop_unless_the_row_says_otherwise() -> None:
    from mas.runtime.boundary.agentcomm.carried import Profile

    receiver_side = Sender("planner", None)
    profile = Profile(("budget.slice",), "", False)
    bag = receiver_side.prepare("researcher", {"budget.slice": 5}, profile, message_id="u1").to_bag()
    context = SimpleNamespace(
        intent="task", headers={}, metadata={}, service="", session_hook=None, message_id="", carried=bag
    )
    strict, client = link()
    with pytest.raises(CarriedRefusal) as raised:
        await strict.asend("researcher", "t", context=context)
    assert "only when the hop is signed" in str(raised.value) and code_of(raised) == "carried.unsupported"
    client.asend_message.assert_not_called()
    loose, client = link()
    loose.signed_only = False
    await loose.asend("researcher", "t", context=context)
    assert cs.FIELDS_KEY in client.asend_message.await_args.kwargs["metadata"]


# ---- over the real A2A HTTP server -----------------------------------------------------------------------------------


class Http:
    """The planner's link on one side; the researcher served as an A2A HTTP app, behind the carried-state gate."""

    def __init__(self) -> None:
        from library_ioa.plugins.a2a.exposure import A2AExposure
        from mas.library.standard.lib.stack import Envelope as StackEnvelope

        self.world = World()
        self.turns: list[str] = []

        def identity(handler):  # a layer that verified the caller (an identity scheme does this in a real stack)
            async def verified(envelope: StackEnvelope) -> Any:
                return await handler(envelope.with_(meta={"sender": "planner"}))

            return verified

        gate = cs.carried_gate(self.world.host, "researcher")
        endpoint = {"protocol": "a2a", "usage": "listen", "url": "http://127.0.0.1:8124"}
        exposure = A2AExposure(endpoint=endpoint, inbound=lambda proceed: identity(gate(proceed)))
        manifest = {"metadata": {"name": "researcher"}, "spec": {"description": "listener"}}
        self.app = exposure.build_app(manifest, lambda prompt, **_: self.turns.append(prompt) or {"text": "ok"})

    def post(self, client: Any, metadata: dict[str, Any], headers: dict[str, str], *, ident: str = "http-1") -> Any:
        message = {
            "role": "ROLE_USER",
            "parts": [{"text": "look into it"}],
            "messageId": ident,
            "contextId": ident,
            "metadata": metadata,
        }
        body = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": message}}
        return client.post("/", json=body, headers={"A2A-Version": "1.0", **headers})


async def test_a_signed_slice_goes_over_http_to_a_real_a2a_server_and_reaches_the_table() -> None:
    from fastapi.testclient import TestClient

    http = Http()
    await http.world.send()
    metadata, headers = http.world.wire()
    with TestClient(http.app) as client:
        answer = http.post(client, metadata, headers)
        assert answer.status_code == 200 and "error" not in answer.json()
        assert held(http.world.researcher) == 300 and http.turns == ["look into it"]
        # the same message again is a replay: refused before the SDK, with its code, and the table does not move
        again = http.post(client, metadata, headers)
        assert again.status_code == 400 and again.json()["error"]["code"] == "carried.untrusted"
        # keys of the extension without the header that activates it
        bare = {k: v for k, v in headers.items() if k.lower() != cs.EXTENSIONS_HEADER}
        refused = http.post(client, metadata, bare)
        assert refused.status_code == 400 and refused.json()["error"]["code"] == "carried.unnegotiated"
        assert held(http.world.researcher) == 300 and http.turns == ["look into it"]
        # a message with no carried state is an ordinary A2A message
        plain = http.post(client, {}, {}, ident="http-2")
        assert plain.status_code == 200 and len(http.turns) == 2
