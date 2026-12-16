#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The framing_layer kit is mutation-tested: each broken layer turns its named invariant red; the good one passes."""

from __future__ import annotations

import re
from typing import Any

import pytest
from mas.library.standard.lib.stack import Envelope, Handler, Layer, StackError
from mas.testkit.contracts.framing_layer import (
    INVARIANTS,
    FramingLayerConformance,
    FramingLayerSubject,
    run_invariants,
)

OWN = "x.kit.frame"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"mark": {"type": "string"}},
    "examples": [{"mark": "m"}],
}
FRAME = re.compile(r"frame:([^\n]+)\nbody:\n(.*)", re.DOTALL)


class Good(Layer):
    """``frame:<context id>`` / ``body:`` / the text, and the context id in the field ``x.kit.frame``."""

    PARAMS_SCHEMA = SCHEMA

    def __init__(self, **params: Any) -> None:
        super().__init__()
        if set(params) - {"mark"}:
            raise StackError("unknown param")

    def frame(self, envelope: Envelope) -> str:
        if not envelope.meta.get("context_id"):
            raise StackError("no context id")
        return f"frame:{envelope.meta['context_id']}\nbody:\n{envelope.payload}"

    def read(self, text: str) -> tuple[str, str] | None:
        found = FRAME.fullmatch(text)
        return (found[1], found[2]) if found else None

    def own_fields(self, envelope: Envelope) -> dict[str, str]:
        return {k: v for k, v in dict(envelope.meta.get("fields") or {}).items() if k != OWN}

    async def asend(self, envelope: Envelope) -> Any:
        if not isinstance(envelope.payload, str):
            return await super().asend(envelope)
        return await super().asend(
            envelope.with_(payload=self.frame(envelope), meta={"fields": self.own_fields(envelope)})
        )

    def serve(self, handler: Handler) -> Handler:
        async def read(envelope: Envelope) -> Any:
            fields = self.own_fields(envelope)
            found = self.read(envelope.payload) if isinstance(envelope.payload, str) else None
            if found is not None:
                fields[OWN] = found[0]
                replace = envelope.meta.get("replace_text")
                if callable(replace):
                    replace(found[1])
                envelope = envelope.with_(payload=found[1])
            return await handler(envelope.with_(meta={"fields": fields}))

        return read


class BadSchema(Good):
    PARAMS_SCHEMA = {"type": "object", "required": 5}


class WrongExample(Good):
    PARAMS_SCHEMA = {**SCHEMA, "examples": [{"mark": 5}]}


class AcceptsAnything(Good):
    PARAMS_SCHEMA = {**SCHEMA, "additionalProperties": True}


class IgnoresUnknown(Good):
    def __init__(self, **params: Any) -> None:
        Layer.__init__(self)


class LosesTrailingNewline(Good):
    def read(self, text: str) -> tuple[str, str] | None:
        found = super().read(text)
        return (found[0], found[1].rstrip("\n")) if found else None


class NoFrame(Good):
    def frame(self, envelope: Envelope) -> str:
        return str(envelope.payload)


class FramesAnywhere(Good):
    """Reads a frame wherever it starts: text in front is cut off, as a split on the marker would."""

    def read(self, text: str) -> tuple[str, str] | None:
        found = re.search(r"frame:([^\n]+)\nbody:\n(.*)", text, re.DOTALL)
        return (found[1], found[2]) if found else None


class NoFields(Good):
    def serve(self, handler: Handler) -> Handler:
        async def strip(seen: Envelope) -> Any:
            return await handler(
                seen.with_(meta={"fields": {k: v for k, v in dict(seen.meta["fields"]).items() if k != OWN}})
            )

        return super().serve(strip)


class PlainName(Good):
    def serve(self, handler: Handler) -> Handler:
        async def rename(seen: Envelope) -> Any:
            fields = {("frame" if k == OWN else k): v for k, v in dict(seen.meta["fields"]).items()}
            return await handler(seen.with_(meta={"fields": fields}))

        return super().serve(rename)


class DropsOtherFields(Good):
    def own_fields(self, envelope: Envelope) -> dict[str, str]:
        return {}


class Sticky(Good):
    """Keeps the fields of the last frame it read and puts them on the next message."""

    last: dict[str, str] = {}

    def serve(self, handler: Handler) -> Handler:
        async def keep(seen: Envelope) -> Any:
            fields = dict(seen.meta["fields"])
            if OWN in fields:
                self.last = {OWN: fields[OWN]}
            return await handler(seen.with_(meta={"fields": {**fields, **self.last}}))

        return super().serve(keep)


class TrustsForgedFields(Good):
    def own_fields(self, envelope: Envelope) -> dict[str, str]:
        return dict(envelope.meta.get("fields") or {})


class ChangesHeaders(Good):
    async def asend(self, envelope: Envelope) -> Any:
        return await super().asend(envelope.with_(headers={"x-added": "1"}))


class DropsMeta(Good):
    def serve(self, handler: Handler) -> Handler:
        async def bare(seen: Envelope) -> Any:
            return await handler(
                Envelope(payload=seen.payload, headers=seen.headers, meta={"fields": seen.meta["fields"]})
            )

        return super().serve(bare)


class NoReplaceText(Good):
    def serve(self, handler: Handler) -> Handler:
        async def silent(envelope: Envelope) -> Any:
            return await super(NoReplaceText, self).serve(handler)(envelope.with_(meta={"replace_text": None}))

        return silent


class FramesNonText(Good):
    async def asend(self, envelope: Envelope) -> Any:
        return await Layer.asend(
            self, envelope.with_(payload=self.frame(envelope.with_(payload=str(envelope.payload))))
        )


class ChangesTheReply(Good):
    def serve(self, handler: Handler) -> Handler:
        inner = super().serve(handler)

        async def louder(envelope: Envelope) -> Any:
            return f"{await inner(envelope)}!"

        return louder


class ChangesTheAnswer(Good):
    async def asend(self, envelope: Envelope) -> Any:
        answer = await super().asend(envelope)
        return answer.upper() if isinstance(answer, str) else answer


class SendsUnframedWithoutContext(Good):
    def frame(self, envelope: Envelope) -> str:
        if not envelope.meta.get("context_id"):
            return str(envelope.payload)
        return super().frame(envelope)


class Swallows(Good):
    async def asend(self, envelope: Envelope) -> Any:
        self._require()
        return "ok"


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(FramingLayerSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (BadSchema, "FL-01"),
    (WrongExample, "FL-01"),
    (AcceptsAnything, "FL-02"),
    (IgnoresUnknown, "FL-02"),
    (LosesTrailingNewline, "FL-03"),
    (NoFrame, "FL-04"),
    (FramesAnywhere, "FL-05"),
    (NoFields, "FL-06"),
    (PlainName, "FL-06"),
    (DropsOtherFields, "FL-06"),
    (Sticky, "FL-06"),
    (TrustsForgedFields, "FL-07"),
    (ChangesHeaders, "FL-08"),
    (DropsMeta, "FL-08"),
    (NoReplaceText, "FL-08"),
    (FramesNonText, "FL-09"),
    (ChangesTheReply, "FL-09"),
    (ChangesTheAnswer, "FL-09"),
    (SendsUnframedWithoutContext, "FL-10"),
    (Swallows, "FL-11"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


def test_a_layer_that_needs_parameters_and_lists_no_example_is_not_checked() -> None:
    class Needs(Good):
        PARAMS_SCHEMA = {k: v for k, v in SCHEMA.items() if k != "examples"} | {"required": ["mark"]}

    assert verdict(Needs, "FL-03") == "skip"


class TestGoodConformance(FramingLayerConformance):
    plugin_class = Good
