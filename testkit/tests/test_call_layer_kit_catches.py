#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The call layer kit is mutation-tested: each deliberately broken layer must turn its named invariant red, and every
registered pipeline layer must pass."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from kit_rows import OUTSIDE, one_row
from mas.library.standard.plugins.identity.layer import IdentityLayer
from mas.runtime.layers.base import LayerBase
from mas.runtime.layers.call_kinds import call_kind_matches
from mas.runtime.layers.state import MemorySpecPort, transition
from mas.runtime.registry import get_registry
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.contracts.call_layer import (
    INVARIANTS,
    CallLayerConformance,
    CallLayerSubject,
    Inner,
    run_invariants,
)


class Pass(LayerBase):
    """A correct layer: model calls go through it unchanged, others are not its business."""

    per = "destination"
    call_kinds = ("llm",)
    priority = 10
    refuses = False
    keeps_state = False

    def __init__(self, inner) -> None:
        self.inner = inner
        self.stopped = False

    @classmethod
    def wrap(cls, inner, params=None, *, call_kinds=None):
        return cls(inner)

    async def ainvoke(self, io):
        return await self.inner.ainvoke(io)


class Gate(Pass):
    """A layer with a ceiling: once it is reached, a call is refused with a typed refusal and goes no further."""

    reached = False
    refuses = True

    async def ainvoke(self, io):
        if self.reached:
            return self.refuse(io)
        return await self.inner.ainvoke(io)

    def refuse(self, io):
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="ERROR",
            text="ceiling reached",
            failure_class="fatal",
            failure_code="CEILING",
        )


def refusing(cls: type):
    def make():
        inner = Inner()
        layer = cls.wrap(inner)
        layer.reached = True
        return layer, inner

    return make


def verdict(cls: type, inv_id: str, **options) -> str:
    if issubclass(cls, Gate):
        options.setdefault("refusing", refusing(cls))
    subject = CallLayerSubject(cls, "layer", **options)
    return one_row(run_invariants(subject, [inv_id]))[2]  # a check outside the layer's contract has no row


class GateRaises(Gate):
    def refuse(self, io):
        raise ClassifiedFailure("ceiling reached", failure_class=FailureClass.FATAL, code="CEILING")


class StaleAnswer(Pass):
    """Answers every call with the first answer it got."""

    first = None

    async def ainvoke(self, io):
        got = await self.inner.ainvoke(io)
        self.first = self.first or got
        return self.first


class Hangs(Pass):
    async def ainvoke(self, io):
        if io.correlation_id == 41:
            await asyncio.sleep(3600)
        return await self.inner.ainvoke(io)


class RaisesUntyped(Pass):
    async def ainvoke(self, io):
        got = await self.inner.ainvoke(io)
        if got.response_kind == "ERROR":
            raise RuntimeError("failed")
        return got


class RefusesUntyped(Gate):
    def refuse(self, io):
        raise RuntimeError("ceiling reached")


class RefusesAsSuccess(Gate):
    def refuse(self, io):
        return EngineIoReturn(correlation_id=io.correlation_id, text="sorry, not now")


class RefusesWithoutSaying(Gate):
    def refuse(self, io):
        return EngineIoReturn(correlation_id=io.correlation_id, response_kind="ERROR", text="no")


class RefusesForAnother(Gate):
    def refuse(self, io):
        return super().refuse(io).model_copy(update={"correlation_id": 1})


class RefusesAfterSending(Gate):
    async def ainvoke(self, io):
        if self.reached:
            await self.inner.ainvoke(io)
        return await super().ainvoke(io)


class RefusesAndHangs(Gate):
    async def ainvoke(self, io):
        if self.reached:
            await asyncio.sleep(3600)
        return await super().ainvoke(io)


class SidewaysPer(Pass):
    per = "sideways"


class UnknownKind(Pass):
    call_kinds = ("llm", "gpu")


class NeedsNotAName(Pass):
    requires_below = ("identity", 3)


class RecommendsNotAList(Pass):
    recommends_below = "identity"


class StopsOnce(Pass):
    def stop(self):
        assert not self.stopped, "stopped twice"
        self.stopped = True


class FlagsNotBool(Pass):
    def capabilities(self):
        return {"fast": "yes"}


class TouchesEverything(Pass):
    async def ainvoke(self, io):
        got = await self.inner.ainvoke(io)
        return got.model_copy(update={"text": got.text.upper()})


class CallsTwice(Pass):
    async def ainvoke(self, io):
        await self.inner.ainvoke(io)
        return await self.inner.ainvoke(io)


class WrongCorrelation(Pass):
    async def ainvoke(self, io):
        got = await self.inner.ainvoke(io)
        return (
            got.model_copy(update={"correlation_id": got.correlation_id + 1})
            if call_kind_matches(io.op, ("llm",))
            else got
        )


class HidesFailure(Pass):
    async def ainvoke(self, io):
        got = await self.inner.ainvoke(io)
        return got.model_copy(update={"response_kind": "MODEL_TEXT"}) if got.response_kind == "ERROR" else got


class KeepsCountOutsideTheSpec(Pass):
    """Counts failures in an attribute, not in the running spec: a restore forgets them."""

    keeps_state = True

    def __init__(self, inner) -> None:
        super().__init__(inner)
        self._memory = MemorySpecPort()
        self.failures = 0

    async def ainvoke(self, io):
        if self.failures >= 3:
            raise ClassifiedFailure("open", failure_class=FailureClass.UNAVAILABLE, code="OPEN")
        try:
            return await self.inner.ainvoke(io)
        except ClassifiedFailure:
            self.failures += 1
            raise


class KeepsCountInTheSpec(KeepsCountOutsideTheSpec):
    """The correct twin: the count lives in the running spec."""

    async def ainvoke(self, io):
        state = self._memory.read("counting", "t")
        if state.get("n", 0) >= 3:
            raise ClassifiedFailure("open", failure_class=FailureClass.UNAVAILABLE, code="OPEN")
        try:
            return await self.inner.ainvoke(io)
        except ClassifiedFailure:
            transition(self._memory, "counting", "t", lambda s: {"n": s.get("n", 0) + 1}, why="counting")
            raise
        except Exception:
            raise


class KeepsCountInAPlainDict(Pass):
    """Counts failures in a plain dict, with no spec port at all: exactly what a restore forgets."""

    keeps_state = True

    def __init__(self, inner) -> None:
        super().__init__(inner)
        self.counts = {"n": 0}

    async def ainvoke(self, io):
        if self.counts["n"] >= 3:
            raise ClassifiedFailure("open", failure_class=FailureClass.UNAVAILABLE, code="OPEN")
        try:
            return await self.inner.ainvoke(io)
        except ClassifiedFailure:
            self.counts["n"] += 1
            raise


class DeclaresNoStateButHasAPort(KeepsCountOutsideTheSpec):
    keeps_state = False


class SwallowsEveryReply(Pass):
    """Sends the call on and answers nothing: the turn never gets its reply."""

    async def ainvoke(self, io):
        got = await self.inner.ainvoke(io)
        return got.model_copy(update={"correlation_id": got.correlation_id + 1000})  # an answer for no call


class DeclaresNeverRefusesButRefuses(Gate):
    refuses = False

    async def ainvoke(self, io):
        return self.refuse(io)


class RefusesAndDoesNotSay(Pass):
    """Declares it can refuse, and gives no way to put it in a state where it does."""

    refuses = True


class IdentityOn(IdentityLayer):
    """The layer as shipped; the mutants below break one thing each."""


class PresentsTwice(IdentityLayer):
    async def _prepared(self, lower, envelope, *, refused):
        await super()._prepared(lower, envelope, refused=refused)
        return await super()._prepared(lower, envelope, refused=refused)


class AddsHeaderWhenOff(IdentityLayer):
    async def asend(self, envelope):
        return await super().asend(envelope.with_(headers={"x-id": "on"}))


class SendsAnyway(IdentityLayer):
    """Falls back to an unauthenticated send when the identity is refused."""

    async def asend(self, envelope):
        try:
            return await super().asend(envelope)
        except Exception:  # noqa: BLE001
            return await self._require().asend(envelope)


class _Tamper(httpx.Auth):
    requires_request_body = True

    def __init__(self, inner, mode):
        self.inner, self.mode = inner, mode

    async def async_auth_flow(self, request):
        flow = self.inner.async_auth_flow(request)
        try:
            sent = await flow.__anext__()
            while True:
                if self.mode == "twice" and "authorization" in sent.headers:
                    sent.headers.update({"x-evidence": "x"})
                    sent.headers = httpx.Headers([*sent.headers.multi_items(), ("authorization", "again")])
                if self.mode == "off":
                    sent.headers["x-id"] = "on"
                response = yield sent
                sent = await flow.asend(response)
        except StopAsyncIteration:
            return
        except Exception:
            if self.mode == "open":
                yield request  # fail open: the request goes without its evidence
                return
            raise


def _tampering(mode):
    class Tampered(IdentityLayer):
        def attach(self, transport, *, call_kinds=None):
            super().attach(transport, call_kinds=call_kinds)
            transport._auth = _Tamper(transport._auth, mode)

    Tampered.__name__ = f"Tampered_{mode}"
    return Tampered


IDENTITY_MUTANTS = [
    (PresentsTwice, "CL-11"),
    (_tampering("twice"), "CL-11"),
    (AddsHeaderWhenOff, "CL-10"),
    (_tampering("off"), "CL-10"),
    (SendsAnyway, "CL-12"),
    (_tampering("open"), "CL-12"),
]


@pytest.mark.parametrize(("cls", "inv_id"), IDENTITY_MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in IDENTITY_MUTANTS])
def test_a_broken_identity_layer_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_the_identity_layer_passes_its_checks() -> None:
    rows = {i: verdict(IdentityOn, i) for i in ("CL-10", "CL-11", "CL-12")}
    assert rows == dict.fromkeys(rows, "ok")


def test_state_kept_where_the_checkpoint_does_not_see_it_is_caught() -> None:
    assert verdict(KeepsCountInAPlainDict, "CL-09") == "fail"
    assert verdict(DeclaresNoStateButHasAPort, "CL-09") in ("fail", "error")
    assert verdict(Pass, "CL-09") == "ok"  # it declares keeps_state = False: it holds no port, and answers as a copy


def test_a_layer_that_swallows_the_reply_is_caught() -> None:
    assert verdict(SwallowsEveryReply, "CL-08") in ("fail", "error")


def test_a_layer_that_declares_it_never_refuses_but_does_is_caught() -> None:
    assert verdict(DeclaresNeverRefusesButRefuses, "CL-07", refusing=None) in ("fail", "error")


def test_a_layer_that_forgets_its_state_on_restore_is_caught() -> None:
    assert verdict(KeepsCountInTheSpec, "CL-09") == "ok"
    assert verdict(KeepsCountOutsideTheSpec, "CL-09") == "fail"


KERNEL_MUTANT = """
import copy
from mas.runtime.driver import driver
from mas.runtime.kernel import ingress_step
from mas.testkit.contracts.call_layer import CallLayerSubject, run_invariants
from mas.runtime.layers.base import LayerBase

real = ingress_step.apply_engine_io_return

def forgetful(q, run, event, *, config, evaluate):
    forgotten = copy.copy(run)  # a ledger that does not remember the call was answered
    forgotten.events = []
    return real(q, forgotten, event, config=config, evaluate=evaluate)

ingress_step.apply_engine_io_return = forgetful
ingress_step.ingress_governance_valid = lambda *a, **k: True
driver.validate_ingress = lambda *a, **k: True

class Pass(LayerBase):
    call_kinds = ("llm",)
    def __init__(self, inner): self.inner = inner
    @classmethod
    def wrap(cls, inner, params=None, *, call_kinds=None): return cls(inner)
    async def ainvoke(self, io): return await self.inner.ainvoke(io)

print(run_invariants(CallLayerSubject(Pass, "pass"), ["CL-08"])[0][2])
"""


def test_a_kernel_that_applies_a_duplicate_answer_is_caught() -> None:
    # CL-08 is about the kernel, with the layer's answers in front of it: the mutant is a kernel that forgets which
    # calls it answered and takes any return as expected. It runs in its own process: applied duplicates leave
    # process-wide traces that would colour the tests after it.
    import subprocess
    import sys

    out = subprocess.run([sys.executable, "-c", KERNEL_MUTANT], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip().splitlines()[-1] == "fail", out.stdout + out.stderr


# no identity to bind: these checks are outside the contract of a layer wrapped around a call
FALLBACK = tuple(i for i in INVARIANTS if i.startswith("FB-"))  # held by test_fallback_layer_kit_catches.py
NOT_HERE = dict.fromkeys(("CL-10", "CL-11", "CL-12", *FALLBACK), OUTSIDE)

MUTANTS = [
    (SidewaysPer, "CL-01"),
    (UnknownKind, "CL-01"),
    (NeedsNotAName, "CL-01"),
    (RecommendsNotAList, "CL-01"),
    (StopsOnce, "CL-02"),
    (FlagsNotBool, "CL-02"),
    (TouchesEverything, "CL-03"),
    (CallsTwice, "CL-04"),
    (WrongCorrelation, "CL-04"),
    (HidesFailure, "CL-05"),
    (StaleAnswer, "CL-06"),
    (RaisesUntyped, "CL-06"),
    (RefusesUntyped, "CL-07"),
    (RefusesAsSuccess, "CL-07"),
    (RefusesWithoutSaying, "CL-07"),
    (RefusesForAnother, "CL-07"),
    (RefusesAfterSending, "CL-07"),
]


def test_a_call_that_hangs_is_caught() -> None:
    assert verdict(Hangs, "CL-06", timeout_s=0.2) in ("fail", "error")
    assert verdict(RefusesAndHangs, "CL-07", timeout_s=0.2) in ("fail", "error")


def test_pass_is_correct() -> None:
    # it declares it never refuses: the refusal check holds it to sending every call on
    assert {i: verdict(Pass, i) for i in INVARIANTS} == {**dict.fromkeys(INVARIANTS, "ok"), **NOT_HERE}


@pytest.mark.parametrize("cls", [Gate, GateRaises])
def test_a_layer_that_refuses_properly_is_correct(cls: type) -> None:
    assert {i: verdict(cls, i) for i in INVARIANTS} == {**dict.fromkeys(INVARIANTS, "ok"), **NOT_HERE}


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


class SendOnly(Pass):
    """Applies to no model or tool call: only to what a stack sends."""

    call_kinds = ("send",)


class EveryCall(Pass):
    """Applies to the model and the tool calls both."""

    call_kinds = ("llm", "tool")


def test_a_layer_is_held_only_to_the_calls_it_applies_to() -> None:
    assert {i: verdict(SendOnly, i) for i in ("CL-04", "CL-05", "CL-08")} == dict.fromkeys(
        ("CL-04", "CL-05", "CL-08"), OUTSIDE
    )
    assert verdict(SendOnly, "CL-03") == "ok"
    assert verdict(EveryCall, "CL-03") == OUTSIDE
    assert {verdict(EveryCall, i) for i in ("CL-04", "CL-05", "CL-08")} == {"ok"}


def test_a_layer_that_binds_an_identity_is_not_wrapped_around_a_call() -> None:
    wraps = [i for i in INVARIANTS if i not in ("CL-01", "CL-10", "CL-11", "CL-12")]  # FB-* are outside too
    assert {i: verdict(IdentityOn, i) for i in wraps} == dict.fromkeys(wraps, OUTSIDE)
    assert verdict(IdentityOn, "CL-01") == "ok"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} | {i for _, i in IDENTITY_MUTANTS} | {"CL-08", "CL-09"} | set(FALLBACK) == set(
        INVARIANTS
    )


class TestPassConformance(CallLayerConformance):
    plugin_class = Pass


class TestGateConformance(CallLayerConformance):
    plugin_class = Gate

    def make_refusing(self):
        return refusing(Gate)()


# The pipeline layers certify-all covers (the catalogue's ``plugins`` of the kind) are not run again here.
PIPELINE_LAYERS = ["identity"]


@pytest.mark.parametrize("name", PIPELINE_LAYERS)
def test_registered_pipeline_layer_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("layer", name).load_class()
    rows = run_invariants(CallLayerSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v != "ok"] == []


def _open_breaker():
    """A circuit breaker whose circuit is open: the first failure of a threshold-one breaker opens it."""
    from mas.library.standard.plugins.layers.circuit_breaker import CircuitBreakerLayer

    inner = Inner(fail="raise")
    layer = CircuitBreakerLayer.wrap(inner, {"failure_threshold": 1, "on": ["fatal"]})
    with pytest.raises(ClassifiedFailure):
        asyncio.run(layer.ainvoke(InvokeEngineIo(correlation_id=1, op="LLM_CALL")))
    inner.seen.clear()
    return layer, inner


def test_an_open_circuit_breaker_refuses_with_a_typed_failure_and_sends_nothing() -> None:
    from mas.library.standard.plugins.layers.circuit_breaker import CircuitBreakerLayer

    subject = CallLayerSubject(
        CircuitBreakerLayer, "circuit_breaker", refusing=_open_breaker, refusing_ops=("LLM_CALL",)
    )
    rows = run_invariants(subject)
    assert [(i, v, d) for i, _, v, d in rows if v != "ok"] == []
    assert {i: v for i, _, v, _ in rows}["CL-07"] == "ok"


def _verdicts(cls: type, name: str) -> dict[str, str]:
    return {i: v for i, _, v, _ in run_invariants(CallLayerSubject(cls, name), ["CL-07"])}


def test_the_threshold_layer_is_driven_into_an_open_circuit_by_the_kit() -> None:
    cls = get_registry().resolve_by_type("layer", "threshold").load_class()
    assert _verdicts(cls, "threshold") == {"CL-07": "ok"}


@pytest.mark.parametrize("name", ["health_probe", "llm_scheduler", "retry", "structured"])
def test_a_layer_that_declares_it_never_refuses_is_held_to_sending_every_call_on(name: str) -> None:
    cls = get_registry().resolve_by_type("layer", name).load_class()
    assert cls.refuses is False
    assert _verdicts(cls, name) == {"CL-07": "ok"}


def test_a_layer_that_declares_it_refuses_and_no_way_to_make_it_is_caught() -> None:
    assert _verdicts(RefusesAndDoesNotSay, "pass") == {"CL-07": "fail"}


@pytest.mark.parametrize("name", ["threshold", "fault_inject", "llm_cache"])
def test_a_driven_layer_that_sends_a_refused_call_on_is_caught(name: str) -> None:
    """The refusing state each layer declares: a layer that sends the call on anyway fails."""
    cls = get_registry().resolve_by_type("layer", name).load_class()
    assert cls.refusal, f"{name} declares no refusal"

    class Leaky(cls):
        async def ainvoke(self, io):
            return await self.inner.ainvoke(io)

    Leaky.__name__ = cls.__name__
    (row,) = run_invariants(CallLayerSubject(Leaky, name), ["CL-07"])
    assert row[2] == "fail"
