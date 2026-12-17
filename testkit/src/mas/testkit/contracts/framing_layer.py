#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The framing layer conformance kit.

A framing layer sits above the identity layer of an agent link and gives the text of a message a frame on the way
down and takes it off on the way up. It writes the frame in ``asend`` (the text becomes the frame and the text), and in
``serve(handler)`` it reads a text that is exactly such a frame: the handler gets the text inside, and what the frame
said is in ``meta["fields"]`` under namespaced names (``x.<owner>.<name>``). Any other text goes on unchanged. The layer
states its parameters as a JSON Schema, ``PARAMS_SCHEMA``, with ``examples`` that make a send work.

The kit builds the layer from each example, binds it over a recording layer below, sends a message with a context id,
and serves a recording handler. It knows nothing of the frame itself: it learns it by sending, and damages it to see
that what is not exactly a frame is left alone.

Run it from the command line, ``mas-ctl verify --plugin framing_layer agentbridge-task``, or in pytest::

    class TestMyLayer(FramingLayerConformance):
        plugin_class = MyLayer
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import jsonschema
import pytest
from mas.library.standard.lib.stack import Envelope, Layer, StackError
from mas.runtime.boundary.receive_api import split_fields
from mas.testkit.contracts.base import NotChecked, make_registry, run_all
from mas.testkit.contracts.layer import check_layer
from mas.testkit.mocks.layer import MockLower

INVARIANTS, invariant = make_registry()

KEEP = "x.kit.keep"
META: dict[str, Any] = {"target": "kit-peer", "context_id": "kit-context", "fields": {KEEP: "1"}}
HEADERS = {"traceparent": "kit-trace"}
BODY = "KIT-BODY"
TEXTS = ["hello", "", "line one\nline two\n", "body:\nx", "x\nbody:\ny", "ünï ☃ ✓", "a" * 20000]


@dataclass
class FramingLayerSubject:
    make: Callable[..., Layer]
    name: str

    def schema(self) -> dict[str, Any]:
        return dict(self.make().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        schema = self.schema()
        if examples := schema.get("examples"):
            return [dict(e) for e in examples]
        if not jsonschema.Draft7Validator(schema).is_valid({}):
            raise NotChecked("its PARAMS_SCHEMA requires parameters and lists no example of them")
        return [{}]

    def down(self, params: dict[str, Any], text: Any, meta: Mapping[str, Any] | None = None) -> tuple[Layer, Any]:
        """A layer built from ``params`` that sent ``text``: the layer and what the layer below received."""
        layer, lower = self.make(**params), MockLower("answer")
        layer.bind(lower)
        layer.start()
        asyncio.run(layer.asend(Envelope(payload=text, headers=HEADERS, meta=dict(META if meta is None else meta))))
        return layer, (lower.seen[-1] if lower.seen else None)

    @staticmethod
    def up(layer: Layer, envelope: Envelope) -> tuple[Envelope, list[str]]:
        """What the handler above ``layer`` received for ``envelope``, and the texts passed to ``replace_text``."""
        got: list[Envelope] = []
        replaced: list[str] = []

        async def handler(seen: Envelope) -> str:
            got.append(seen)
            return "reply"

        meta = {**envelope.meta, "replace_text": replaced.append}
        assert asyncio.run(layer.serve(handler)(envelope.with_(meta=meta))) == "reply", "the reply was changed"
        return got[0], replaced


def _frame(s: FramingLayerSubject, params: dict[str, Any], text: str = BODY) -> tuple[Layer, Envelope]:
    layer, sent = s.down(params, text)
    assert sent is not None, f"{params}: a send with a context id did not reach the layer below"
    return layer, Envelope(payload=sent.payload, headers=HEADERS, meta={"target": "kit-peer", "fields": {KEEP: "1"}})


def _owned(s: FramingLayerSubject, params: dict[str, Any]) -> dict[str, str]:
    """The fields the layer adds when it reads a frame."""
    layer, framed = _frame(s, params)
    fields = s.up(layer, framed)[0].meta.get("fields") or {}
    return {k: v for k, v in fields.items() if k != KEEP}


@invariant("FL-01", "It declares its parameters as a valid JSON Schema (draft 7) for an object, in PARAMS_SCHEMA.")
def _declares(s: FramingLayerSubject) -> None:
    schema = s.schema()
    try:
        jsonschema.Draft7Validator.check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise AssertionError(f"PARAMS_SCHEMA is not a valid JSON Schema: {exc.message}") from None
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert jsonschema.Draft7Validator(schema).is_valid(params), f"its own example {params} is refused"
        assert isinstance(s.make(**params), Layer), f"{params}: it does not build a layer"


@invariant("FL-02", "The schema refuses a parameter the layer does not read, and the layer refuses it with StackError.")
def _unknown_param(s: FramingLayerSubject) -> None:
    schema = s.schema()
    for params in s.examples():
        bad = {**params, "__nope__": 1}
        assert not jsonschema.Draft7Validator(schema).is_valid(bad), "PARAMS_SCHEMA accepts a parameter nothing reads"
        try:
            s.make(**bad)
        except StackError:
            continue
        raise AssertionError(f"{bad}: the layer was built with a parameter nothing reads")


@invariant("FL-03", "What one side frames the other side reads back: the handler gets the text that was sent.")
def _round_trip(s: FramingLayerSubject) -> None:
    for params in s.examples():
        for text in TEXTS:
            layer, sent = s.down(params, text)
            assert sent is not None, f"{params}: the send did not reach the layer below"
            seen, _ = s.up(layer, Envelope(payload=sent.payload, meta={"target": "kit-peer"}))
            assert seen.payload == text, f"{params}: {text[:30]!r} came back as {str(seen.payload)[:60]!r}"


@invariant("FL-04", "It frames: the layer below receives a text that is not the text, and the text is inside it.")
def _frames(s: FramingLayerSubject) -> None:
    for params in s.examples():
        _, sent = s.down(params, BODY)
        assert sent is not None and sent.payload != BODY, f"{params}: the text went down as it was"
        assert BODY in sent.payload, f"{params}: the text is not in what went down"


@invariant("FL-05", "A text that is not exactly a frame reaches the handler unchanged, a damaged frame included.")
def _passthrough(s: FramingLayerSubject) -> None:
    for params in s.examples():
        layer, framed = _frame(s, params)
        lines = framed.payload.split("\n")
        edge = next(i for i, line in enumerate(lines) if BODY in line)
        damaged = {
            "cut before the body": "\n".join(lines[:edge]),
            "text in front": "junk\n" + framed.payload,
            "text in front on the same line": "junk" + framed.payload,
            "no text": "",
        }
        for i in range(edge):
            damaged[f"line {i} removed"] = "\n".join(lines[:i] + lines[i + 1 :])
            damaged[f"line {i} emptied"] = "\n".join(lines[:i] + [""] + lines[i + 1 :])
            if i + 1 < edge:
                damaged[f"lines {i} and {i + 1} swapped"] = "\n".join(
                    lines[:i] + [lines[i + 1], lines[i]] + lines[i + 2 :]
                )
        damaged.update({f"plain {i}": text for i, text in enumerate(TEXTS)})
        for what, text in damaged.items():
            seen, replaced = s.up(layer, Envelope(payload=text, meta={"target": "kit-peer", "fields": {KEEP: "1"}}))
            assert seen.payload == text, f"{params}: {what}: the text was changed to {str(seen.payload)[:60]!r}"
            assert not replaced, f"{params}: {what}: replace_text was called for a text that is no frame"
            assert dict(seen.meta["fields"]) == {KEEP: "1"}, f"{params}: {what}: the fields changed"


@invariant("FL-06", "What a frame says is in the message fields under namespaced names; the other fields are kept.")
def _fields(s: FramingLayerSubject) -> None:
    for params in s.examples():
        layer, framed = _frame(s, params)
        seen, _ = s.up(layer, framed)
        fields = dict(seen.meta.get("fields") or {})
        assert fields.get(KEEP) == "1", f"{params}: the other fields of the message were lost"
        owned = {k: v for k, v in fields.items() if k != KEEP}
        assert owned, f"{params}: what the frame says is nowhere in the fields"
        assert all(isinstance(v, str) for v in owned.values()), f"{params}: a field value is not text"
        kept, ignored = split_fields(owned)
        assert not ignored, f"{params}: the host drops the names {ignored} (use x.<owner>.<name>)"
        # nothing is kept from one message to the next
        again, _ = s.up(layer, Envelope(payload="plain", meta={"target": "kit-peer"}))
        assert not any(k in (again.meta.get("fields") or {}) for k in owned), f"{params}: a field outlived its message"


@invariant("FL-07", "A field the layer owns that arrives with a message is dropped: only a frame it read sets one.")
def _forged(s: FramingLayerSubject) -> None:
    for params in s.examples():
        owned = _owned(s, params)
        forged = {name: "forged" for name in owned}
        layer, framed = _frame(s, params)
        plain, _ = s.up(layer, Envelope(payload="plain", meta={"target": "kit-peer", "fields": forged}))
        assert not any(k in (plain.meta.get("fields") or {}) for k in owned), f"{params}: a forged field got through"
        real, _ = s.up(layer, framed.with_(meta={"fields": {**forged, KEEP: "1"}}))
        assert {k: v for k, v in real.meta["fields"].items() if k != KEEP} == owned, f"{params}: a forged field won"


@invariant(
    "FL-08", "Only the text and the fields change: headers, meta and replace_text agree with what the handler got."
)
def _untouched(s: FramingLayerSubject) -> None:
    for params in s.examples():
        layer, sent = s.down(params, BODY)
        assert dict(sent.headers) == HEADERS, f"{params}: the headers of the send changed"
        assert {k: v for k, v in sent.meta.items() if k != "fields"} == {
            k: v for k, v in META.items() if k != "fields"
        }, f"{params}: the meta of the send changed"
        framed = Envelope(payload=sent.payload, headers=HEADERS, meta={"target": "kit-peer", "sender": "kit-sender"})
        seen, replaced = s.up(layer, framed)
        assert dict(seen.headers) == HEADERS, f"{params}: the headers of the message changed"
        assert {k: v for k, v in seen.meta.items() if k not in ("fields", "replace_text")} == {
            "target": "kit-peer",
            "sender": "kit-sender",
        }, f"{params}: the meta of the message changed"
        assert replaced == [seen.payload], f"{params}: replace_text got {replaced!r}, the handler {seen.payload!r}"


@invariant("FL-09", "A payload that is not text, and every answer, pass through unchanged.")
def _not_text(s: FramingLayerSubject) -> None:
    for params in s.examples():
        payload = {"not": "text"}
        _, sent = s.down(params, payload)
        assert sent is None or sent.payload == payload, f"{params}: a payload that is not text was changed"
        layer, framed = _frame(s, params)
        seen, _ = s.up(layer, Envelope(payload=payload, meta={"target": "kit-peer"}))
        assert seen.payload == payload, f"{params}: a payload that is not text was changed on receive"
        lower = MockLower(framed.payload)  # the layer below answers with a text that looks like a frame
        layer.bind(lower)
        assert asyncio.run(layer.asend(Envelope(payload="x", meta=dict(META)))) == framed.payload, "the answer changed"


@invariant("FL-10", "A send it cannot frame is refused with StackError or framed anyway; never sent as it was.")
def _unframeable(s: FramingLayerSubject) -> None:
    for params in s.examples():
        for meta in ({"target": "kit-peer"}, {"target": "kit-peer", "context_id": ""}):
            try:
                layer, sent = s.down(params, BODY, meta)
            except StackError:
                continue
            assert sent is not None and sent.payload != BODY, f"{params}: {meta}: the text went down with no frame"
            seen, _ = s.up(layer, Envelope(payload=sent.payload, meta={"target": "kit-peer"}))
            assert seen.payload == BODY, f"{params}: {meta}: what it sent without a context id does not read back"


@invariant("FL-11", "It meets the layer contract: unbound send fails, lifecycle repeats, capabilities only grow.")
def _layer_contract(s: FramingLayerSubject) -> None:
    for params in s.examples():
        asyncio.run(check_layer(lambda params=params: s.make(**params), meta={"context_id": "kit-context"}))


def run_invariants(subject: FramingLayerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class FramingLayerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self, **params: Any) -> Layer:
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class(**params)

    def _subject(self) -> FramingLayerSubject:
        return FramingLayerSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
