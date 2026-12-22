#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``agentbridge-task`` layer: the task header of the AGNTCY agentbridge, written on send, read on receive.

The framed texts come from three places. ``RENDERED`` and ``OWNER_TASK`` are from the agentbridge sources
(a2aproject/agentbridge, release agntcy-agentbridge-cli-v0.8.2, commit f58ee60884fc58188ed71ccb713867ca2c167407):

- ``RENDERED``: what ``render_task_message`` (crates/agentbridge_mas/src/experiments/mod.rs) makes of the task of its
  test ``sample_task`` (task id ``task-1``, class ``Development``, epoch 3, body ``hello world``). The Rust test only
  asserts fragments of it; the whole text is the ``format!`` of that function applied to those values.
- ``OWNER_TASK``: the literal in the tests of crates/agentbridge/src/owner_intake.rs (``task_id: t-1`` ...).

``GOLDEN`` and ``WRAPPED`` were made by the real Rust functions (``tests/rust/agentbridge_task.rs``:
``render_task_message`` and ``wrap_vp`` copied from agentbridge commit f064e8df01d3a816d59b2a9d4f5ca5e760540c8f and
polis commit 97f24d51e0d50def1b273817186f921b4cee5274) for every ``PatternKind``. ``test_against_the_rust_functions``
builds that file with ``rustc`` when there is one and compares in both directions on many more texts.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from library_ioa.plugins.a2a.carrier import A2A_CARRIER
from library_ioa.plugins.agentbridge.task import (
    EPOCH,
    PATTERN,
    TASK_ID,
    AgentbridgeTaskLayer,
    TaskHeader,
    frame,
    strip_credential,
    unframe,
)
from library_ioa.plugins.identity.did_key import did_of
from mas.library.standard.lib.identity.principal import bind
from mas.library.standard.lib.stack import Envelope, StackError, StackHandle
from mas.library.standard.plugins.identity.layer import IdentityLayer
from mas.runtime.contracts.receive_api import split_fields
from mas.runtime.registry import get_registry
from mas.runtime.secrets.ref import SecretRef
from mas.testkit.contracts.framing_layer import FramingLayerConformance
from mas.testkit.contracts.layer import check_layer
from mas.testkit.mocks.identity import bound_secrets
from mas.testkit.mocks.layer import MockLower

RENDERED = "task_id: task-1\npattern: Development\nepoch: 3\nbody:\nhello world"
OWNER_TASK = "task_id: t-1\npattern: Development\nepoch: 0\nbody:\nchannel request"
U64_MAX = (1 << 64) - 1

GOLDEN = [
    ("Preference", "task-1", 3, "hello world", "task_id: task-1\npattern: Preference\nepoch: 3\nbody:\nhello world"),
    (
        "Preference",
        "a\nb\npattern: X",
        18446744073709551615,
        "l1\nbody:\nl2\n",
        "task_id: a\nb\npattern: X\npattern: Preference\nepoch: 18446744073709551615\nbody:\nl1\nbody:\nl2\n",
    ),
    ("Preference", "", 0, "", "task_id: \npattern: Preference\nepoch: 0\nbody:\n"),
    ("Cascade", "task-1", 3, "hello world", "task_id: task-1\npattern: Cascade\nepoch: 3\nbody:\nhello world"),
    (
        "Cascade",
        "a\nb\npattern: X",
        18446744073709551615,
        "l1\nbody:\nl2\n",
        "task_id: a\nb\npattern: X\npattern: Cascade\nepoch: 18446744073709551615\nbody:\nl1\nbody:\nl2\n",
    ),
    ("Cascade", "", 0, "", "task_id: \npattern: Cascade\nepoch: 0\nbody:\n"),
    ("Resource", "task-1", 3, "hello world", "task_id: task-1\npattern: Resource\nepoch: 3\nbody:\nhello world"),
    (
        "Resource",
        "a\nb\npattern: X",
        18446744073709551615,
        "l1\nbody:\nl2\n",
        "task_id: a\nb\npattern: X\npattern: Resource\nepoch: 18446744073709551615\nbody:\nl1\nbody:\nl2\n",
    ),
    ("Resource", "", 0, "", "task_id: \npattern: Resource\nepoch: 0\nbody:\n"),
    ("Development", "task-1", 3, "hello world", "task_id: task-1\npattern: Development\nepoch: 3\nbody:\nhello world"),
    (
        "Development",
        "a\nb\npattern: X",
        18446744073709551615,
        "l1\nbody:\nl2\n",
        "task_id: a\nb\npattern: X\npattern: Development\nepoch: 18446744073709551615\nbody:\nl1\nbody:\nl2\n",
    ),
    ("Development", "", 0, "", "task_id: \npattern: Development\nepoch: 0\nbody:\n"),
    ("Unmapped", "task-1", 3, "hello world", "task_id: task-1\npattern: Unmapped\nepoch: 3\nbody:\nhello world"),
    (
        "Unmapped",
        "a\nb\npattern: X",
        18446744073709551615,
        "l1\nbody:\nl2\n",
        "task_id: a\nb\npattern: X\npattern: Unmapped\nepoch: 18446744073709551615\nbody:\nl1\nbody:\nl2\n",
    ),
    ("Unmapped", "", 0, "", "task_id: \npattern: Unmapped\nepoch: 0\nbody:\n"),
]
WRAPPED = {  # wrap_vp(token, RENDERED)
    "tok~en": "POLIS-VP/1\nvp_token: tok~en\n\n" + RENDERED,
    "eyJhbGciOiJFZERTQSJ9.eyJpc3MiOiJkaWQ6d2ViOngifQ.c2ln~ZGlzYw~": (
        "POLIS-VP/1\nvp_token: eyJhbGciOiJFZERTQSJ9.eyJpc3MiOiJkaWQ6d2ViOngifQ.c2ln~ZGlzYw~\n\n" + RENDERED
    ),
}


def test_the_header_of_the_agentbridge_is_written_and_read() -> None:
    assert frame(TaskHeader("task-1", "Development", 3), "hello world") == RENDERED
    assert unframe(RENDERED) == (TaskHeader("task-1", "Development", 3), "hello world")
    assert unframe(OWNER_TASK) == (TaskHeader("t-1", "Development", 0), "channel request")


@pytest.mark.parametrize(("pattern", "task_id", "epoch", "body", "text"), GOLDEN)
def test_what_the_rust_sender_wrote_is_what_we_write_and_read(pattern, task_id, epoch, body, text) -> None:
    assert frame(TaskHeader(task_id, pattern, epoch), body) == text
    assert unframe(text) == (TaskHeader(task_id, pattern, epoch), body)


def test_every_pattern_kind_of_the_agentbridge_is_covered() -> None:
    assert {g[0] for g in GOLDEN} == {"Preference", "Cascade", "Resource", "Development", "Unmapped"}


def test_the_body_is_everything_after_the_first_body_line() -> None:
    assert unframe("task_id: a\npattern: Cascade\nepoch: 1\nbody:\nl1\nbody:\nl2\n") == (
        TaskHeader("a", "Cascade", 1),
        "l1\nbody:\nl2\n",
    )
    assert unframe("task_id: a\npattern: Cascade\nepoch: 1\nbody:\n") == (TaskHeader("a", "Cascade", 1), "")


NOT_A_HEADER = {
    "no header": "hello world",
    "empty": "",
    "header only": "task_id: a\npattern: Cascade\nepoch: 1",
    "body line without a newline": "task_id: a\npattern: Cascade\nepoch: 1\nbody:",
    "fields in another order": "pattern: Cascade\ntask_id: a\nepoch: 1\nbody:\nx",
    "a field is missing": "task_id: a\nepoch: 1\nbody:\nx",
    "an extra field": "task_id: a\npattern: Cascade\nepoch: 1\nextra: 1\nbody:\nx",
    "pattern with a digit": "task_id: a\npattern: Cascade2\nepoch: 1\nbody:\nx",
    "epoch is negative": "task_id: a\npattern: Cascade\nepoch: -1\nbody:\nx",
    "epoch is not a number": "task_id: a\npattern: Cascade\nepoch: one\nbody:\nx",
    "epoch is not ascii": "task_id: a\npattern: Cascade\nepoch: ٣\nbody:\nx",
    "epoch over 64 bits": f"task_id: a\npattern: Cascade\nepoch: {U64_MAX + 1}\nbody:\nx",
    "first field is another one": "name: a\npattern: Cascade\nepoch: 1\nbody:\nx",
    "text before the header": "hi\ntask_id: a\npattern: Cascade\nepoch: 1\nbody:\nx",
    "pattern line is not the one before the epoch": "task_id: a\nepoch: 1\npattern: Cascade\nbody:\nx",
}


@pytest.mark.parametrize("case", list(NOT_A_HEADER))
def test_a_text_that_is_not_the_header_is_not_read(case: str) -> None:
    assert unframe(NOT_A_HEADER[case]) is None


def test_nothing_is_bounded_but_what_the_agentbridge_bounds() -> None:
    task_id = "a" * 100_000
    text = frame(TaskHeader(task_id, "Z", U64_MAX), "x")
    assert unframe(text) == (TaskHeader(task_id, "Z", U64_MAX), "x")


@pytest.mark.parametrize(
    "header",
    [
        TaskHeader("a\nbody:", "Cascade", 1),
        TaskHeader("a\nbody:\nb", "Cascade", 1),
        TaskHeader("a", "Cascade\n", 1),
        TaskHeader("a", "Cascade2", 1),
        TaskHeader("a", "", 1),
        TaskHeader("a", "Cascade", -1),
        TaskHeader("a", "Cascade", U64_MAX + 1),
    ],
)
def test_a_header_that_would_not_read_back_is_refused_when_written(header: TaskHeader) -> None:
    with pytest.raises(ValueError, match="task header"):
        frame(header, "x")


# --- the layer ------------------------------------------------------------------------------------------------


def _sent(layer: AgentbridgeTaskLayer, text: Any = "hi", **meta: Any) -> Envelope:
    lower = MockLower("answer")
    layer.bind(lower)
    asyncio.run(layer.asend(Envelope(payload=text, meta={"target": "b", **meta})))
    return lower.seen[-1]


def _received(layer: AgentbridgeTaskLayer, text: str, **meta: Any) -> Envelope:
    got: list[Envelope] = []

    async def handler(envelope: Envelope) -> str:
        got.append(envelope)
        return "reply"

    assert asyncio.run(layer.serve(handler)(Envelope(payload=text, meta=meta))) == "reply"
    return got[0]


def test_a_send_takes_the_task_id_from_the_context_the_pattern_and_epoch_from_the_row() -> None:
    sent = _sent(AgentbridgeTaskLayer(pattern="Cascade", epoch=7), context_id="ctx-9")
    assert sent.payload == "task_id: ctx-9\npattern: Cascade\nepoch: 7\nbody:\nhi"
    assert sent.meta["context_id"] == "ctx-9"


def test_the_epoch_is_zero_unless_a_row_or_a_send_says_otherwise() -> None:
    assert _sent(AgentbridgeTaskLayer(pattern="Cascade"), context_id="c").payload.splitlines()[2] == "epoch: 0"


def test_the_fields_of_a_send_win_and_are_taken_out_of_the_fields() -> None:
    fields = {TASK_ID: "t-5", PATTERN: "Resource", EPOCH: "12", "x.me.keep": "1"}
    sent = _sent(AgentbridgeTaskLayer(pattern="Cascade", epoch=7), context_id="ctx", fields=fields)
    assert sent.payload == "task_id: t-5\npattern: Resource\nepoch: 12\nbody:\nhi"
    assert sent.meta["fields"] == {"x.me.keep": "1"}


@pytest.mark.parametrize(
    ("params", "meta", "fields"),
    [
        ({}, {"context_id": "c"}, {}),  # no pattern
        ({"pattern": "Cascade"}, {}, {}),  # no task id
        ({"pattern": "Cascade"}, {"context_id": "c"}, {EPOCH: "soon"}),
        ({"pattern": "Cascade"}, {"context_id": "c"}, {EPOCH: "-1"}),
        ({"pattern": "Cascade"}, {"context_id": "c"}, {TASK_ID: "a\nbody:"}),
        ({"pattern": "Cascade"}, {"context_id": "c"}, {PATTERN: "no way"}),
    ],
)
def test_a_send_that_cannot_be_framed_is_refused_and_nothing_goes_down(params, meta, fields) -> None:
    layer, lower = AgentbridgeTaskLayer(**params), MockLower()
    layer.bind(lower)
    with pytest.raises(StackError, match="agentbridge-task"):
        asyncio.run(layer.asend(Envelope(payload="hi", meta={"target": "b", **meta, "fields": fields})))
    assert lower.seen == []


@pytest.mark.parametrize(
    "params", [{"pattern": ""}, {"pattern": "Cascade2"}, {"epoch": -1}, {"epoch": U64_MAX + 1}, {"x": 1}]
)
def test_the_params_are_checked_by_their_schema(params: dict[str, Any]) -> None:
    with pytest.raises(StackError, match="agentbridge-task: params"):
        AgentbridgeTaskLayer(**params)


def test_a_header_is_read_into_the_fields_and_the_agent_gets_the_body() -> None:
    kept: list[str] = []
    seen = _received(AgentbridgeTaskLayer(), RENDERED, fields={"x.me.keep": "1"}, replace_text=kept.append)
    assert seen.payload == "hello world" and kept == ["hello world"]
    assert seen.meta["fields"] == {"x.me.keep": "1", TASK_ID: "task-1", PATTERN: "Development", EPOCH: "3"}
    kept_by_host, ignored = split_fields(seen.meta["fields"])
    assert kept_by_host == seen.meta["fields"] and not ignored


def test_any_other_text_and_any_other_payload_is_passed_on_unchanged() -> None:
    layer = AgentbridgeTaskLayer()
    for text in (*NOT_A_HEADER.values(), "x\nbody:\ny"):
        assert _received(layer, text).payload == text
    assert _received(layer, {"not": "text"}).payload == {"not": "text"}  # type: ignore[arg-type]


def test_a_field_of_the_layers_names_that_a_message_brings_is_dropped() -> None:
    forged = {TASK_ID: "evil", PATTERN: "Evil", EPOCH: "9", "x.me.keep": "1"}
    assert _received(AgentbridgeTaskLayer(), "plain", fields=forged).meta["fields"] == {"x.me.keep": "1"}
    assert _received(AgentbridgeTaskLayer(), RENDERED, fields=forged).meta["fields"][TASK_ID] == "task-1"


def test_a_reply_has_no_header_and_an_answer_that_looks_like_one_is_returned_as_it_is() -> None:
    layer, lower = AgentbridgeTaskLayer(pattern="Cascade"), MockLower(RENDERED)
    layer.bind(lower)
    assert asyncio.run(layer.asend(Envelope(payload="q", meta={"target": "b", "context_id": "c"}))) == RENDERED


# --- the credential layer (POLIS-VP/1) the agentbridge puts between the binding and the task -------------------------


@pytest.mark.parametrize("token", list(WRAPPED))
def test_a_credential_layer_is_dropped_and_the_task_after_it_is_read(token: str) -> None:
    assert strip_credential(WRAPPED[token]) == RENDERED
    kept: list[str] = []
    seen = _received(AgentbridgeTaskLayer(), WRAPPED[token], replace_text=kept.append)
    assert seen.payload == "hello world" and kept == ["hello world"]
    assert seen.meta["fields"][TASK_ID] == "task-1"
    assert token not in str(seen.meta["fields"])  # the token is dropped unread, never put in the fields


def test_a_credential_layer_before_a_plain_text_is_dropped_too() -> None:
    kept: list[str] = []
    seen = _received(AgentbridgeTaskLayer(), "POLIS-VP/1\nvp_token: t\n\nplain", replace_text=kept.append)
    assert seen.payload == "plain" and kept == ["plain"] and not seen.meta["fields"]


CUT_LAYERS = {  # each is refused by split_vp of the Rust crate
    "wrong field": "POLIS-VP/1\nother: x\n\npayload",
    "no blank line": "POLIS-VP/1\nvp_token: x\npayload",
    "empty token": "POLIS-VP/1\nvp_token: \n\npayload",
    "cut": "POLIS-VP/1\nvp_token: tok",
    "cut before the blank line": "POLIS-VP/1\nvp_token: tok\n",
    "too long": "POLIS-VP/1\nvp_token: " + "a" * 8192 + "\n\npayload",
}


@pytest.mark.parametrize("case", list(CUT_LAYERS))
def test_a_malformed_credential_layer_is_refused_and_the_agent_never_runs(case: str) -> None:
    with pytest.raises(ValueError):
        strip_credential(CUT_LAYERS[case])
    with pytest.raises(StackError, match="credential layer|vp_token"):
        _received(AgentbridgeTaskLayer(), CUT_LAYERS[case])


@pytest.mark.parametrize(
    "text",
    [
        "say POLIS-VP/1\nvp_token: x\n\nhi",
        " POLIS-VP/1\nvp_token: x\n\nhi",
        "POLIS-VP/10\nvp_token: x\n\nhi",
        "POLIS-VP/1",
    ],
)
def test_text_that_only_looks_like_a_credential_layer_is_left_alone(text: str) -> None:
    assert strip_credential(text) == text
    assert _received(AgentbridgeTaskLayer(), text).payload == text


def test_the_largest_credential_layer_that_fits_is_dropped() -> None:
    token = "a" * (8192 - (len("POLIS-VP/1") + 1 + len("vp_token: ") + 2))
    assert strip_credential(f"POLIS-VP/1\nvp_token: {token}\n\np") == "p"
    with pytest.raises(ValueError):
        strip_credential(f"POLIS-VP/1\nvp_token: {token}a\n\np")


# --- against the real Rust functions -----------------------------------------------------------------------------

RUST = Path(__file__).parent / "rust" / "agentbridge_task.rs"


@pytest.fixture(scope="module")
def rust(tmp_path_factory: pytest.TempPathFactory):
    compiler = shutil.which("rustc")
    if compiler is None:
        pytest.skip("no rustc")
    binary = tmp_path_factory.mktemp("rust") / "agentbridge_task"
    subprocess.run([compiler, "--edition", "2021", "-O", str(RUST), "-o", str(binary)], check=True, capture_output=True)

    def call(*args: str) -> str:
        return subprocess.run([str(binary), *args], check=True, capture_output=True, text=True).stdout.strip()

    return call


def _hex(text: str) -> str:
    return text.encode().hex()


def test_against_the_rust_functions(rust) -> None:
    """Both ways: what Rust renders our layer reads, what our layer writes the Rust listener cuts the same."""
    ids = ["task-1", "", "a b", "a\nb\npattern: X", "ünï ☃", "x" * 5000, "a\r\nb"]
    bodies = ["hello", "", "l1\nbody:\nl2\n", "task_id: n\npattern: Cascade\nepoch: 1\nbody:\nz", "☃\n"]
    for pattern in ("Preference", "Cascade", "Resource", "Development", "Unmapped"):
        for task_id in ids:
            for epoch in (0, 3, U64_MAX):
                for body in bodies:
                    text = bytes.fromhex(rust("render", pattern, _hex(task_id), str(epoch), _hex(body))).decode()
                    header = TaskHeader(task_id, pattern, epoch)
                    assert frame(header, body) == text, (pattern, task_id, epoch, body)  # we write what Rust writes
                    assert unframe(text) == (header, body)  # we read what Rust writes
                    cut = bytes.fromhex(rust("receive", _hex(text))).decode()
                    assert cut == body  # and Rust cuts what we write the same way
    # a credential layer, made by Rust, in front of a task made by Rust
    for token in ("tok~en", "a" * 50):
        wrapped = bytes.fromhex(rust("wrap", _hex(token), _hex(RENDERED))).decode()
        assert strip_credential(wrapped) == RENDERED
        assert _received(AgentbridgeTaskLayer(), wrapped).payload == "hello world"


TEXTS = [
    "",
    "plain",
    "x\nbody:\ny",
    "task_id: a\nbody:\nz",
    "task_id: a\npattern: Cascade\nbody:\nz",
    "pattern: Cascade\ntask_id: a\nepoch: 1\nbody:\nz",
    "task_id: a\npattern: Cascade\nepoch: -1\nbody:\nz",
    "task_id: a\npattern: Cascade\nepoch: 99999999999999999999\nbody:\nz",
    "hi\ntask_id: a\npattern: Cascade\nepoch: 1\nbody:\nz",
    RENDERED,
    OWNER_TASK,
    "POLIS-VP/1\nvp_token: t\n\nplain\nbody:\nq",
    *CUT_LAYERS.values(),
    *WRAPPED.values(),
]


@pytest.mark.parametrize("text", TEXTS)
def test_the_listener_and_the_layer_agree_on_what_the_agent_gets(rust, text: str) -> None:
    """Rust refuses what we refuse. For a text with a header both give the body. For any other text we pass it on
    (after the credential layer) where Rust would still cut at a ``body:`` line it finds: that is the one difference."""
    cut = rust("receive", _hex(text))
    try:
        ours = _received(AgentbridgeTaskLayer(), text).payload
    except StackError:
        assert cut == "ERR"
        return
    assert cut != "ERR"
    rust_body = bytes.fromhex(cut).decode()
    after_credential = strip_credential(text)
    if unframe(after_credential) is not None:
        assert ours == rust_body
    else:
        assert ours == after_credential
        if "\nbody:\n" not in after_credential:
            assert rust_body == ours


# --- registered, and the layer contract --------------------------------------------------------------------------


def test_it_is_a_registered_layer_that_needs_a_layer_below() -> None:
    from library_ioa.plugins.a2a.layer import A2ALayer
    from library_ioa.plugins.slim import SlimAgentComm
    from mas.library.standard.lib.stack.handle import layer_classes

    info = get_registry().resolve_by_type("layer", "agentbridge-task")
    assert info is not None and info.load_class() is AgentbridgeTaskLayer
    chain = [{"type": t, "params": {}} for t in ("slim", "a2a-rpc", "identity", "agentbridge-task")]
    assert layer_classes(chain)[0] is SlimAgentComm and layer_classes(chain)[1] is A2ALayer
    assert layer_classes(chain)[3] is AgentbridgeTaskLayer
    assert AgentbridgeTaskLayer.needs_lower and AgentbridgeTaskLayer(pattern="Cascade").wraps_inbound


def test_a_stack_without_an_identity_layer_still_builds_and_the_advice_says_what_is_lost() -> None:
    from mas.library.standard.lib.stack.handle import advise, layer_classes
    from mas.runtime.layers.compose import layer_recommends_below, layer_requires_below

    assert layer_requires_below({"layer": "agentbridge-task"}) == ()
    assert layer_recommends_below({"layer": "agentbridge-task"}) == ("identity",)
    chain = [{"type": t, "params": {"pattern": "Cascade"}} for t in ("slim", "a2a-rpc", "agentbridge-task")]
    StackHandle("desk", chain)  # builds: nothing is required
    [line] = advise(chain, layer_classes(chain))
    assert line == (
        "layer 'agentbridge-task' works without a layer that provides 'identity' (the header is then only what the "
        "sender wrote; an identity layer below puts it inside the seal and makes it trusted); "
        "add one below it, for example 'identity'"
    )
    with_identity = [*chain[:2], {"type": "identity", "params": {}}, chain[2]]
    assert advise(with_identity, layer_classes(with_identity)) == []


def test_validate_suggests_the_declaration_when_it_is_missing_and_is_quiet_when_it_is_there() -> None:
    import yaml
    from mas.ctl.validate.layer_declarations import layer_findings

    path = Path(__file__).parents[1] / "library.yaml"
    rows = yaml.safe_load(path.read_text(encoding="utf-8"))["plugins"]
    row = next(r for r in rows if r.get("name") == "agentbridge-task")
    assert layer_findings(row, rows) == []
    bare = {**row, "attributes": {"priority": 20}}
    [(level, message)] = layer_findings(bare, rows)
    assert level == "warning" and "add `recommends_below: [identity]`" in message


def test_it_meets_the_layer_contract() -> None:
    asyncio.run(check_layer(lambda: AgentbridgeTaskLayer(pattern="Cascade"), meta={"context_id": "c"}))


class TestFramingLayerConformance(FramingLayerConformance):
    plugin_class = AgentbridgeTaskLayer


# --- above the identity layer: the header is inside the seal -----------------------------------------------------

ME, OTHER = (Ed25519PrivateKey.generate() for _ in range(2))
AUD = {"protocol": "a2a", "target": "acme/lab/room"}
ANY = {"policy": "anyone", "policies": {"anyone": {"provider": "any-authenticated", "params": {}}}}


def _pem(key: Ed25519PrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def _identity(secret: str, **params: Any) -> IdentityLayer:
    return IdentityLayer(
        identity="ab",
        scheme="agentbridge",
        params={"key": SecretRef(name=secret), **params},
        audience=AUD,
        agent_id="a",
        authorize=ANY,
    )


class A2aLower(MockLower):
    """A bottom layer that carries what A2A carries: text a scheme may wrap."""

    CARRIER = A2A_CARRIER


def test_the_header_is_sealed_with_the_message_and_read_after_it_is_verified() -> None:
    with bound_secrets({"me": _pem(ME), "other": _pem(OTHER)}):
        sender_id = _identity("other", seal_to=did_of(ME))
        sender_task = AgentbridgeTaskLayer(pattern="Development", epoch=3)
        lower = A2aLower("answer")
        sender_id.bind(lower)
        sender_task.bind(sender_id)
        asyncio.run(sender_task.asend(Envelope(payload="hello world", meta={"target": "b", "context_id": "task-1"})))
        wire = lower.seen[-1]

        # what is on the wire is the envelope of the seal: neither the header nor the text can be read in it
        assert "task_id" not in str(wire.payload) and "hello world" not in str(wire.payload)

        got: list[Envelope] = []

        async def agent(envelope: Envelope) -> str:
            got.append(envelope)
            return "ok"

        receiver_id = _identity("me")
        receiver_id.bind(A2aLower())
        handler = receiver_id.serve(AgentbridgeTaskLayer().serve(agent))
        envelope = Envelope(
            payload=wire.payload, headers=wire.headers, meta={**wire.meta, "protocol": "a2a", "carrier": A2A_CARRIER}
        )
        assert asyncio.run(handler(envelope)) == "ok"
    assert got[0].payload == "hello world"
    fields = got[0].meta["fields"]
    assert (fields[TASK_ID], fields[PATTERN], fields[EPOCH]) == ("task-1", "Development", "3")
    assert got[0].meta["principal"]["subject"] == did_of(OTHER)


# --- a real chain: a SLIM node, A2A over it, the identity layer with the agentbridge scheme, this layer --------------


async def test_a_real_chain_over_a_local_slim_node_in_both_directions(slim_node: str) -> None:
    """slim -> a2a-rpc -> identity (agentbridge scheme, sealed) -> agentbridge-task, two agents with their own keys."""
    agents = {"alice": Ed25519PrivateKey.generate(), "bob": Ed25519PrivateKey.generate()}
    secrets = {f"k-{name}": _pem(key) for name, key in agents.items()}
    inbox: dict[str, list[Any]] = {"alice": [], "bob": []}

    class Host:
        """What the agent's inbox is: it keeps the message the layers handed it, fields included."""

        fallback_session = "chain"

        def __init__(self, agent_id: str) -> None:
            self.agent_id = agent_id

        def note_received(self) -> None:
            pass

        async def aput(self, envelope: Any, **_: Any) -> str:
            inbox[self.agent_id].append(envelope)
            return f"{self.agent_id} got {envelope.body}"

    async def run_turn(agent_id: str, task: str, *rest: Any) -> str:
        raise AssertionError("the inbox takes the message")

    def handle_for(name: str, peer: str) -> StackHandle:
        chain = [
            {
                "type": "slim",
                "params": {
                    "url": slim_node,
                    "identity": "acme/lab/chain",
                    "secret": "e4aaecb9ae0b23b82086bb8a8633e01fba16ae8d9c1379a613c00838",
                    "timeout_s": 5.0,
                },
            },
            {"type": "a2a-rpc"},
            {
                "type": "identity",
                "params": {
                    "identity": "ab",
                    "scheme": "agentbridge",
                    "params": {"key": SecretRef(name=f"k-{name}"), "seal_to": did_of(agents[peer])},
                    "authorize": ANY,
                },
            },
            # written first on purpose: the stack puts it above identity by its priority
            {"type": "agentbridge-task", "params": {"pattern": "Development", "epoch": 4}},
        ]
        return StackHandle(name, chain, run_turn, inbox_of=Host)

    with bound_secrets(secrets):
        ha, hb = handle_for("alice", "bob"), handle_for("bob", "alice")
        try:
            alice, bob = ha.link("alice"), hb.link("bob")
            with bind({"actor": "alice"}):
                assert await alice.asend("bob", "hello bob", context_id="task-a") == "bob got hello bob"
            with bind({"actor": "bob"}):
                assert await bob.asend("alice", "hello alice", context_id="task-b") == "alice got hello alice"
        finally:
            ha.close()
            hb.close()
    # each agent was handed the body, not the header, and the three fields of the header
    for who, task, epoch in (("bob", "task-a", "4"), ("alice", "task-b", "4")):
        (got,) = inbox[who]
        assert got.body == f"hello {who}"
        assert {k: v for k, v in got.fields.items() if k.startswith("x.agentbridge.")} == {
            TASK_ID: task,
            PATTERN: "Development",
            EPOCH: epoch,
        }
