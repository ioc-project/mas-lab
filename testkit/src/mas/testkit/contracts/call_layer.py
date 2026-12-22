#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The call layer conformance kit.

A call layer wraps the next call of an agent's pipeline (a model call, a tool call): ``wrap(inner, params)`` builds
the layer over ``inner``, whose ``ainvoke(io)`` answers one call. A layer states which kinds of call it applies to; for
any other it must be invisible. This kit wraps a scripted inner call and checks what the pipeline relies on.

Run it from the command line, ``mas-ctl verify --plugin call_layer retry``, or in pytest::

    class TestMyLayer(CallLayerConformance):
        plugin_class = MyLayer

A layer declares what it is with class attributes: ``call_kinds`` (the calls it applies to), ``binds_identity`` (it is
installed on a transport, not wrapped around a call), ``keeps_state``, ``refuses`` and, for a layer that refuses,
``refusal`` (how to put it in a state where it refuses the next call: the params it is wrapped with, the number of
failing calls to make first and the operations it then refuses).

Hooks (all optional): ``params`` (what ``wrap`` is given), ``make_refusing()`` (a layer that is in a state where it
refuses the next call, with the inner call it wraps; it takes the place of ``refusal``) and ``timeout_s`` (how long a
call may take to answer, default 5 seconds).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()

KINDS = {"llm", "tool", "send"}
OPS = {"llm": "LLM_CALL", "tool": "TOOL_CALL"}


class Inner:
    """The next call: answers every io with the same return, and counts what reached it.

    ``fail`` makes it fail for every call: ``"return"`` answers an error for that call, ``"raise"`` raises a typed
    failure, ``"unavailable"`` one of the class that opens a breaker.
    None is retryable, so a layer that retries does not wait."""

    def __init__(self, answer: EngineIoReturn | None = None, *, fail: str = "") -> None:
        self.answer = answer
        self.fail = fail
        self.seen: list[InvokeEngineIo] = []

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        self.seen.append(io)
        if self.fail == "raise":
            raise ClassifiedFailure("inner failed", failure_class=FailureClass.FATAL, code="INNER")
        if self.fail == "unavailable":
            raise ClassifiedFailure("inner is down", failure_class=FailureClass.UNAVAILABLE, code="DOWN")
        if self.fail == "return":
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="ERROR",
                text="inner failed",
                failure_class="fatal",
                failure_code="INNER",
            )
        return self.answer or EngineIoReturn(correlation_id=io.correlation_id, text="inner")


@dataclass
class CallLayerSubject:
    """``make(inner)`` builds the layer over ``inner``; ``cls`` is the layer class.

    ``refusing()`` returns ``(layer, inner)``: a layer in a state where it refuses the next call, and the call it
    wraps; ``refusing_ops`` are the calls it then refuses. ``timeout_s`` is how long a call may take to answer."""

    cls: type
    name: str
    params: dict = field(default_factory=dict)
    refusing: Callable[[], tuple[Any, Inner]] | None = None
    refusing_ops: tuple[str, ...] = ("LLM_CALL", "TOOL_CALL")
    timeout_s: float = 5.0

    def make(self, inner: Any) -> Any:
        return self.cls.wrap(inner, dict(self.params))


def _io(op: str, n: int = 7) -> InvokeEngineIo:
    return InvokeEngineIo(correlation_id=n, op=op)


def _kinds(cls: type) -> tuple[str, ...]:
    return tuple(getattr(cls, "call_kinds", ()) or ())


def declared(s: CallLayerSubject) -> set[str]:
    """The optional features the layer class declares: what it binds, and the calls it applies to."""
    if getattr(s.cls, "binds_identity", False):
        return {"binds_identity"}
    kinds = _kinds(s.cls)
    out = {"wraps_calls"}
    if getattr(s.cls, "falls_back", False):
        out.add("falls_back")
        out.update(
            feature
            for feature, name in (("max_routes", "max_routes"), ("deadline", "deadline_s"))
            if _fb_param(s, name)
        )
    if any(k in kinds for k in OPS):
        out.add("applies_to_calls")
    if any(k not in kinds for k in OPS):
        out.add("partial_kinds")
    return out


def _call(layer: Any, io: InvokeEngineIo) -> EngineIoReturn:
    return asyncio.run(layer.ainvoke(io))


@invariant(
    "CL-01",
    "It declares where it sits with values the pipeline reads: per, call kinds, priority, what it provides and needs.",
)
def _declared(s: CallLayerSubject) -> None:
    c = s.cls
    assert getattr(c, "per", "") in ("", "all", "destination"), f"per is {c.per!r}"
    kinds = tuple(getattr(c, "call_kinds", ()) or ())
    assert set(kinds) <= KINDS, f"call_kinds {kinds} names kinds the pipeline does not have"
    assert getattr(c, "priority", None) is None or isinstance(c.priority, int), f"priority is {c.priority!r}"
    for names in ("provides", "requires_below", "recommends_below"):
        got = getattr(c, names, ())
        assert isinstance(got, tuple) and all(isinstance(n, str) and n for n in got), f"{names} is {got!r}"
    assert isinstance(getattr(c, "why", ""), str), "why is not text"
    for flag in ("stores_llm_responses", "paces_llm_calls", "observes_failures"):
        assert isinstance(getattr(c, flag, False), bool), f"{flag} is not a bool"


@invariant("CL-02", "It starts and stops as often as it is asked, and says what it can do as flags.")
def _lifecycle(s: CallLayerSubject) -> None:
    layer = s.make(Inner())
    layer.start()
    layer.start()
    caps = layer.capabilities()
    assert isinstance(caps, dict) and all(isinstance(v, bool) for v in caps.values()), f"capabilities are {caps!r}"
    layer.stop()
    layer.stop()


@invariant("CL-03", "A call of a kind it does not apply to goes through as it is: the inner call's answer, untouched.")
def _transparent(s: CallLayerSubject) -> None:
    for kind in [k for k in OPS if k not in _kinds(s.cls)]:
        inner = Inner()
        layer = s.make(inner)
        got = _call(layer, _io(OPS[kind]))
        assert [io.correlation_id for io in inner.seen] == [7], f"a {kind} call did not reach the inner call once"
        assert got == EngineIoReturn(correlation_id=7, text="inner"), f"a {kind} call came back changed: {got}"


@invariant(
    "CL-04", "A call it applies to comes back as the same call's answer, from one call of the inner one at most."
)
def _applies(s: CallLayerSubject) -> None:
    for kind in [k for k in OPS if k in _kinds(s.cls)]:
        inner = Inner()
        got = _call(s.make(inner), _io(OPS[kind], 11))
        assert isinstance(got, EngineIoReturn), f"a {kind} call answered {type(got).__name__}"
        assert got.correlation_id == 11, f"a {kind} call for 11 came back as {got.correlation_id}"
        assert len(inner.seen) <= 1, f"a {kind} call reached the inner call {len(inner.seen)} times"


@invariant("CL-05", "A failure of the inner call is not turned into a success.")
def _failure_stays(s: CallLayerSubject) -> None:
    for kind in [k for k in OPS if k in _kinds(s.cls)]:
        failed = EngineIoReturn(correlation_id=5, response_kind="ERROR", text="boom", failure_class="permanent")
        got = _call(s.make(Inner(failed)), _io(OPS[kind], 5))
        assert got.response_kind == "ERROR", f"a failed {kind} call came back as {got.response_kind}"


Answer = EngineIoReturn | ClassifiedFailure


async def _answer(layer: Any, io: InvokeEngineIo, timeout_s: float) -> Answer:
    """One call's outcome: the return, or the typed failure it raised. A hang or any other exception is a fault."""
    try:
        return await asyncio.wait_for(layer.ainvoke(io), timeout_s)
    except TimeoutError:
        raise AssertionError(f"call {io.correlation_id} was not answered within {timeout_s}s") from None
    except ClassifiedFailure as exc:
        return exc
    except Exception as exc:
        raise AssertionError(
            f"call {io.correlation_id} raised {type(exc).__name__}, not a typed failure: the kernel gets an error "
            "it cannot classify"
        ) from exc


def _answers(layer: Any, ios: list[InvokeEngineIo], timeout_s: float) -> list[Answer]:
    async def together() -> list[Answer]:
        return list(await asyncio.gather(*(_answer(layer, io, timeout_s) for io in ios)))

    return asyncio.run(together())


@invariant(
    "CL-06",
    "Every call gets one answer within the timeout, carrying that call's id, when calls overlap and when it fails.",
)
def _one_answer(s: CallLayerSubject) -> None:
    for fail in ("", "return", "raise"):
        for op in OPS.values():
            ids = [1, 2, 41, 1_000_000, 7]
            inner = Inner(fail=fail)
            got = _answers(s.make(inner), [_io(op, n) for n in ids], s.timeout_s)
            assert len(got) == len(ids), f"{len(ids)} calls were answered {len(got)} times"
            for n, answer in zip(ids, got, strict=True):
                what = f"a {op} call for {n}{' that fails' if fail else ''}"
                if isinstance(answer, EngineIoReturn):
                    assert answer.correlation_id == n, f"{what} came back as {answer.correlation_id}"
                elif not fail:
                    raise AssertionError(f"{what} raised {answer!r} though the inner call succeeded")


def _refusing_state(s: CallLayerSubject) -> tuple[Callable[[], tuple[Any, Inner]], tuple[str, ...]]:
    """How to put the layer in a state where it refuses: what the caller gave, else what the layer declares
    (``refusal``: the params it is wrapped with, the failing calls to make first, the operations it then refuses)."""
    if s.refusing is not None:
        return s.refusing, s.refusing_ops
    spec = getattr(s.cls, "refusal", None)
    assert spec, (
        "it declares it can refuse a call (refuses = True) and no way to put it in a state where it does (refusal)"
    )

    def make() -> tuple[Any, Inner]:
        inner = Inner(fail="raise" if spec.get("failures") else "")
        layer = s.cls.wrap(inner, dict(spec.get("params") or {}))
        for n in range(int(spec.get("failures", 0))):
            try:
                asyncio.run(layer.ainvoke(_io("LLM_CALL", 1 + n)))
            except ClassifiedFailure:
                pass
        inner.seen.clear()
        return layer, inner

    return make, tuple(spec["ops"])


def _never_refuses(s: CallLayerSubject) -> None:
    """A layer that declares ``refuses = False`` must send on every call it handles, whatever the inner call does."""
    for kind, op in OPS.items():
        if kind not in _kinds(s.cls):
            continue
        for fail in ("", "return", "raise", "unavailable"):
            inner = Inner(fail=fail)
            _answers(s.make(inner), [_io(op, 5)], s.timeout_s)
            assert inner.seen, f"it declares it never refuses, but a {op} call (inner {fail or 'ok'}) was not sent on"


@invariant(
    "CL-07",
    "A layer that refuses answers with a typed refusal for that call, sends nothing on, and never raises "
    "anything else.",
)
def _refusal(s: CallLayerSubject) -> None:
    if s.refusing is None and not getattr(s.cls, "refuses", True):
        _never_refuses(s)  # it declares it never refuses: every call it handles is sent on
        return
    refusing, ops = _refusing_state(s)
    for op in ops:
        layer, inner = refusing()
        sent = len(inner.seen)
        (answer,) = _answers(layer, [_io(op, 9)], s.timeout_s)
        if isinstance(answer, EngineIoReturn):
            assert answer.correlation_id == 9, f"the refusal of call 9 carries the id {answer.correlation_id}"
            assert answer.response_kind == "ERROR", f"a refused {op} call was answered {answer.response_kind}"
            assert answer.failure_class or answer.failure_code, "the refusal says neither its class nor its code"
        assert len(inner.seen) == sent, f"a refused {op} call was sent on to the next call"


def _engine_for_kernel(layer_of: Callable[[Any], Any], seen: Callable[[EngineIoReturn], None]) -> Any:
    """A kernel engine whose calls go through the layer; ``seen`` is told each return before the kernel gets it."""
    from mas.testkit.contracts.design_pattern_world import Engine

    layer = layer_of(Engine())

    class Through(Engine):
        async def ainvoke(self, io):
            got = await layer.ainvoke(io)
            seen(got)
            return got

    return Through()


@invariant(
    "CL-08",
    "An answer delivered a second time (a lower layer answering twice, a late duplicate), while the turn goes on or "
    "after it, is dropped by the kernel: no second effect, whatever the layer answered first.",
)
def _duplicate_dropped(s: CallLayerSubject) -> None:
    from mas.runtime.driver.instance import RuntimeInstance
    from mas.runtime.kernel.config import KernelConfig

    given: list[EngineIoReturn] = []
    holder: list[Any] = []
    drops: list[str] = []

    def state() -> str:
        return repr((holder[0].kernel.q, holder[0].kernel.run))

    def replay(answer: EngineIoReturn) -> None:
        before = state()
        result = holder[0].kernel.transition(answer)
        effects = [e for e in result.egress if type(e).__name__ != "NoOp"]
        if effects or state() != before:
            drops.append(
                f"the answer to call {answer.correlation_id}, delivered again while the turn went on, "
                f"{'made the kernel act: ' + str([type(e).__name__ for e in effects]) if effects else 'changed it'}"
            )

    def seen(answer: EngineIoReturn) -> None:
        for earlier in given:  # every answer given before arrives again, ahead of this one
            replay(earlier)
        given.append(answer)

    inst = RuntimeInstance.from_parts(
        engine=_engine_for_kernel(s.make, seen),
        config=KernelConfig(pattern_plugin_id="react", agent_id=f"kit-{uuid.uuid4().hex[:8]}", max_auto_steps=12),
    )
    holder.append(inst)
    trace = inst.run_user_text("go")
    assert given, "no call of the turn went through the layer, though it declares call kinds it applies to"
    if not getattr(s.cls, "stores_llm_responses", False):
        # A layer that declares it stores model responses replays the scripted model's tool request for the same
        # request for ever, so its turn runs to its step limit: the replays above are still checked. For any other
        # layer the turn must end with a reply.
        assert trace.client_responses, "a turn through this layer does not end with a reply to the client"
    assert not drops, drops[0]
    for answer in (*given, *reversed(given)):  # and after the turn
        replay(answer)
    assert not drops, drops[0]


def _port_of(layer: Any) -> Any:
    from mas.runtime.layers.state import MemorySpecPort

    return next((v for v in vars(layer).values() if isinstance(v, MemorySpecPort)), None)


def _outcome(layer: Any, inner: Inner, io: InvokeEngineIo, timeout_s: float) -> tuple:
    sent = len(inner.seen)
    (answer,) = _answers(layer, [io], timeout_s)
    reached = len(inner.seen) > sent
    if isinstance(answer, EngineIoReturn):
        return (
            "return",
            answer.response_kind,
            answer.correlation_id,
            answer.failure_class,
            answer.failure_code,
            reached,
        )
    return ("raised", answer.failure_class.value, getattr(answer, "code", ""), reached)


@invariant(
    "CL-09",
    "What a layer keeps in the running spec is all it needs to go on: a layer rebuilt over the state the first one "
    "recorded, as the session's checkpoint restores it, answers the next calls as the first does.",
)
def _in_checkpoint(s: CallLayerSubject) -> None:
    import copy
    import json

    if not getattr(s.cls, "keeps_state", True):
        assert _port_of(s.make(Inner())) is None, (
            "it declares it keeps no state (keeps_state = False) but holds a spec port"
        )
        return  # it keeps nothing in the spec, so there is nothing a checkpoint could lose
    for fail in ("unavailable", "raise", "return"):
        for op in OPS.values():
            for k in range(8):  # k failed calls, then the layer is saved and a copy is restored
                inner = Inner(fail=fail)
                first = s.make(inner)
                for n in range(k):
                    _outcome(first, inner, _io(op, 100 + n), s.timeout_s)
                port = _port_of(first)  # none: it keeps nothing in the spec, so nothing is saved
                saved = json.loads(json.dumps({n: port.targets(n) for n in port._states})) if port else {}
                inner2 = Inner(fail=fail)
                second = s.make(inner2)
                for name, targets in copy.deepcopy(saved).items():
                    for target, st in targets.items():
                        _port_of(second).swap(name, target, {}, st, reason="restore")
                for n in range(3):
                    one = _outcome(first, inner, _io(op, 200 + n), s.timeout_s)
                    two = _outcome(second, inner2, _io(op, 200 + n), s.timeout_s)
                    assert one == two, (
                        f"after {k} failed {op} calls ({fail}), the layer that kept running answers call {n} with "
                        f"{one} and one rebuilt from the state it recorded with {two}: it keeps state the "
                        "checkpoint does not hold"
                    )


def _refused(exc: BaseException) -> bool:
    from mas.runtime.contracts.agent_comm import AgentCommError

    return isinstance(exc, AgentCommError)


@invariant(
    "CL-10",
    "An identity layer over a wallet that presents nothing (an off identity) is invisible: the message and the "
    "request go down as they were, with no header and nothing added.",
)
def _identity_off(s: CallLayerSubject) -> None:
    from mas.testkit.contracts import call_layer_identity as world

    for between in (0, 2):
        w = world.send_world(s.cls, off=True, between=between)
        for n in range(3):
            sent = w.message(n)
            w.send(n)
            got = w.lower.sent[-1]
            assert got.payload == sent.payload, "the layer changed the message of an off identity"
            assert not got.headers, f"the layer added headers {sorted(got.headers)} for an off identity"
            extra = set(got.meta) - set(sent.meta) - {"session_hook"}
            assert not extra, f"the layer added {sorted(extra)} to the message of an off identity"
    off = world.call_world(s.cls, off=True)
    bare = world.MockHttpTransport()
    for n in range(3):
        off.transport.call(n)
        bare.call(n)
        got, want = off.transport.served[-1], bare.served[-1]
        assert dict(got.headers) == dict(want.headers), (
            f"an off identity changed the headers of a request: {sorted(set(got.headers) ^ set(want.headers))}"
        )
        assert got.content == want.content, "an off identity changed the body of a request"


@invariant(
    "CL-11",
    "Every outbound request carries its evidence exactly once, whatever sits between the layer and the transport: "
    "one presentation per send, one header value on the wire, one resend to answer a challenge.",
)
def _identity_evidence_once(s: CallLayerSubject) -> None:
    from mas.testkit.contracts import call_layer_identity as world

    for between in (0, 1, 3):
        w = world.send_world(s.cls, between=between)
        for n in range(3):
            asked, left = len(w.wallet.asked), w.left
            w.send(n)
            assert w.wallet.asked[asked:] == ["initiate"], f"send {n}: the wallet was asked {w.wallet.asked[asked:]}"
            assert w.left == left + 1, f"send {n}: {w.left - left} messages went down, not one"
            headers = dict(w.lower.sent[-1].headers)
            assert headers.get("authorization") == world.TOKEN, f"send {n}: the evidence is not on the message"
            assert len(headers) == 1, f"send {n}: the message carries {sorted(headers)}"
    for challenge in (False, True):
        c = world.call_world(s.cls, challenge_first=challenge)
        for n in range(3):
            asked, served = len(c.wallet.asked), c.left
            reply = c.transport.call(n)
            assert reply.status_code == 200, f"request {n}: answered {reply.status_code}"
            sent = c.transport.served[served:]
            assert len(sent) == (2 if challenge else 1), f"request {n}: {len(sent)} requests went out"
            for request in sent:
                assert request.headers.get_list("authorization") == [world.TOKEN], (
                    f"request {n}: the evidence is on the wire {len(request.headers.get_list('authorization'))} times"
                )
            assert c.wallet.asked[asked:] == (["initiate", "challenge"] if challenge else ["initiate"]), (
                f"request {n}: the wallet was asked {c.wallet.asked[asked:]}"
            )


@invariant(
    "CL-12",
    "Nothing leaves under a revoked credential: after the identity is revoked, every send and every request is "
    "refused with a typed refusal and nothing reaches the layer below or the wire.",
)
def _no_request_after_revocation(s: CallLayerSubject) -> None:
    import asyncio

    from mas.testkit.contracts import call_layer_identity as world

    def revoke(caller: Any, how: str) -> None:
        if how == "identity":
            asyncio.run(caller.revoke(world.MAIN))
        else:
            caller.notify_revoked("*")

    for how in ("identity", "wallet"):
        w = world.send_world(s.cls, between=1)
        w.send(0)
        left = w.left
        revoke(w.caller, how)
        for n in range(1, 4):
            try:
                w.send(n)
            except Exception as exc:  # noqa: BLE001
                assert _refused(exc), f"send {n} after revocation raised {type(exc).__name__}, not a refusal"
            else:
                raise AssertionError(f"send {n} went through after the identity was revoked ({how})")
            assert w.left == left, f"a message left after the identity was revoked ({how}), send {n}"
        c = world.call_world(s.cls)
        c.transport.call(0)
        served = c.left
        revoke(c.caller, how)
        for n in range(1, 4):
            try:
                c.transport.call(n)
            except Exception as exc:  # noqa: BLE001
                assert _refused(exc), f"request {n} after revocation raised {type(exc).__name__}, not a refusal"
            else:
                raise AssertionError(f"request {n} went out after the identity was revoked ({how})")
            assert c.left == served, f"a request left after the identity was revoked ({how}), request {n}"


KIT = Kit(INVARIANTS, "call_layer", declared)
run_invariants = KIT.run


class Routes:
    """The route stage below a fallback layer, scripted: each route behaves as its word says (``ok``, ``transient``,
    ``unavailable``, ``fatal``, ``never_sent`` or ``sleep``) and counts the calls it got. It passes over the routes the
    call skips, as the real stage does, and says :class:`NoRoute` when none is left."""

    def __init__(self, **routes: str) -> None:
        self.behaviour, self.calls, self.deadlines = dict(routes), {name: 0 for name in routes}, []

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        from mas.runtime.layers.call import CALL, skipped_routes
        from mas.runtime.reliability.classes import NoRoute, RouteFailed

        call = CALL.get()
        self.deadlines.append(call.meta.get("deadline_s") if call is not None else None)
        left = [name for name in self.behaviour if name not in skipped_routes()]
        if not left:
            raise NoRoute("kit")
        name, how = left[0], self.behaviour[left[0]]
        self.calls[name] += 1
        if how == "sleep":
            await asyncio.sleep(0.08)
            how = "transient"
        if how == "ok":
            return EngineIoReturn(correlation_id=io.correlation_id, text=name)
        classes = {"transient": FailureClass.TRANSIENT, "fatal": FailureClass.FATAL}
        cause = ClassifiedFailure(
            f"{name} failed", failure_class=classes.get(how, FailureClass.UNAVAILABLE), code=how.upper()
        )
        cause.sent = how != "never_sent"
        raise RouteFailed(name, cause)


def _fb_call(kind: str, *, idempotent: bool = True) -> Any:
    from mas.runtime.layers.call import Call, send_call_of, tool_call_of

    if kind == "llm":
        return Call("llm", {"model": "kit"}, "llm:kit")
    if kind == "tool":
        return tool_call_of("kit_tool", {}, owner=1, cid=7)
    return send_call_of("kit-peer", "hi", idempotent=idempotent)


def _fb_run(
    s: CallLayerSubject, routes: Routes, kind: str = "llm", *, idempotent: bool = True, **params: Any
) -> Answer:
    """One call of *kind* through the layer over *routes*: its answer, or the typed failure it raised."""
    from mas.runtime.layers.call import CALL, announce

    layer = s.cls.wrap(routes, {**s.params, **params})
    token = announce(_fb_call(kind, idempotent=idempotent))
    try:
        return asyncio.run(_answer(layer, _io(OPS.get(kind, "TRANSPORT_MSG"), 7), s.timeout_s))
    finally:
        CALL.reset(token)


@invariant("FB-01", "It tries the routes in the order the stage gives them, each at most once, and stops at the last.")
def _fb_order(s: CallLayerSubject) -> None:
    from mas.runtime.reliability.classes import RoutesExhausted

    routes = Routes(a="transient", b="unavailable", c="transient")
    answer = _fb_run(s, routes, max_routes=3) if _fb_param(s, "max_routes") else _fb_run(s, routes)
    assert isinstance(answer, RoutesExhausted), f"every route failed and it answered {answer!r}"
    assert [f.route for f in answer.failures] == ["a", "b", "c"], f"it tried {[f.route for f in answer.failures]}"
    assert routes.calls == {"a": 1, "b": 1, "c": 1}, f"a route was called more than once: {routes.calls}"
    ok = Routes(a="unavailable", b="ok", c="ok")
    got = _fb_run(s, ok)
    assert isinstance(got, EngineIoReturn) and got.text == "b", f"it did not go to the next route: {got!r}"
    assert ok.calls == {"a": 1, "b": 1, "c": 0}, f"a route after the answer was called: {ok.calls}"


def _fb_param(s: CallLayerSubject, name: str) -> bool:
    return name in (getattr(s.cls, "PARAMS_SCHEMA", {}).get("properties") or {})


@invariant(
    "FB-02", "Only a failure of a class it moves on from moves the call on; a fatal one is raised as it was, untouched."
)
def _fb_classes(s: CallLayerSubject) -> None:
    routes = Routes(a="fatal", b="ok")
    answer = _fb_run(s, routes)
    assert isinstance(answer, ClassifiedFailure) and answer.failure_class is FailureClass.FATAL, (
        f"a fatal failure answered {answer!r}"
    )
    assert answer.code == "FATAL", "the fatal failure was wrapped, not raised as it was"
    assert routes.calls["b"] == 0, "a fatal failure went on to the next route"


@invariant("FB-03", "A success on the first route passes through as it came, with nothing added to it.")
def _fb_clean(s: CallLayerSubject) -> None:
    got = _fb_run(s, Routes(a="ok", b="ok"))
    assert got == EngineIoReturn(correlation_id=7, text="a"), f"a first-route success came back changed: {got!r}"


@invariant(
    "FB-04", "A success after a failed route says which route failed and why, in cache_events, once per failed route."
)
def _fb_stamps(s: CallLayerSubject) -> None:
    got = _fb_run(s, Routes(a="transient", b="unavailable", c="ok"))
    assert isinstance(got, EngineIoReturn) and got.text == "c", f"it did not reach the third route: {got!r}"
    stamps = [(e.get("route"), e.get("failure")) for e in got.cache_events]
    assert stamps == [("a", "TRANSIENT"), ("b", "UNAVAILABLE")], f"the failed routes are stamped {stamps}"


@invariant("FB-05", "When every route failed it raises RoutesExhausted carrying each route's failure, in order.")
def _fb_exhausted(s: CallLayerSubject) -> None:
    from mas.runtime.reliability.classes import RouteFailed, RoutesExhausted

    answer = _fb_run(s, Routes(a="transient", b="transient"))
    assert isinstance(answer, RoutesExhausted), f"every route failed and it answered {answer!r}"
    assert all(isinstance(f, RouteFailed) for f in answer.failures) and len(answer.failures) == 2
    assert answer.failure_class is FailureClass.TRANSIENT, "the failures agree and the class is not theirs"


@invariant(
    "FB-06", "It never retries inside a route and never waits between routes: each route is called once, at once."
)
def _fb_no_retry(s: CallLayerSubject) -> None:
    import time

    routes = Routes(a="transient", b="transient")
    start = time.monotonic()
    _fb_run(s, routes)
    assert time.monotonic() - start < 0.5, "it waited between routes"
    assert set(routes.calls.values()) == {1}, f"a route was called more than once: {routes.calls}"


@invariant("FB-07", "It tries at most max_routes routes.")
def _fb_bound(s: CallLayerSubject) -> None:
    routes = Routes(a="transient", b="transient", c="transient", d="transient")
    _fb_run(s, routes, max_routes=2)
    assert routes.calls == {"a": 1, "b": 1, "c": 0, "d": 0}, f"max_routes: 2 tried {routes.calls}"


@invariant("FB-08", "One deadline covers every route: the time a route used is taken from what the next one gets.")
def _fb_deadline(s: CallLayerSubject) -> None:
    routes = Routes(a="sleep", b="ok")
    answer = _fb_run(s, routes, deadline_s=0.05)
    assert routes.calls["b"] == 0, "a spent deadline went on to the next route"
    assert isinstance(answer, ClassifiedFailure), f"a spent deadline answered {answer!r}"
    given = Routes(a="transient", b="ok")
    _fb_run(s, given, deadline_s=30)
    assert given.deadlines[0] is not None and given.deadlines[1] <= given.deadlines[0] <= 30, (
        f"the routes were given the deadlines {given.deadlines}"
    )


@invariant("FB-09", "A name with no route is raised as NoRoute, not as every route failing.")
def _fb_no_route(s: CallLayerSubject) -> None:
    from mas.runtime.reliability.classes import NoRoute

    answer = _fb_run(s, Routes())
    assert isinstance(answer, NoRoute), f"a name with no route answered {answer!r}"


@invariant(
    "FB-10",
    "A tool or send that must not run twice never runs on two routes: after its request left, no class moves it on; "
    "when the request never left, it does.",
)
def _fb_once(s: CallLayerSubject) -> None:
    for kind in ("tool", "send"):
        for how in ("transient", "unavailable"):
            routes = Routes(a=how, b="ok")
            answer = _fb_run(s, routes, kind, idempotent=False)
            assert routes.calls["b"] == 0, f"a {kind} that failed ({how}) after it was sent ran on a second route"
            assert isinstance(answer, ClassifiedFailure), f"a failed {kind} answered {answer!r}"
        routes = Routes(a="never_sent", b="ok")
        answer = _fb_run(s, routes, kind, idempotent=False)
        assert isinstance(answer, EngineIoReturn) and answer.text == "b", (
            f"a {kind} whose request never left did not go to the next route: {answer!r}"
        )
    repeatable = Routes(a="transient", b="ok")
    answer = _fb_run(s, repeatable, "send", idempotent=True)
    assert isinstance(answer, EngineIoReturn), f"a send that says it may repeat did not go on: {answer!r}"


class CallLayerConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    plugin_class: type | None = None
    params: dict | None = None
    timeout_s: float = 5.0

    def make_refusing(self) -> tuple[Any, Inner] | None:
        """A layer that refuses the next call, and the inner call it wraps; ``None`` if it never refuses."""
        return None

    def _subject(self) -> CallLayerSubject:
        assert self.plugin_class is not None, "set plugin_class"
        refusing = self.make_refusing
        refuses = type(self).make_refusing is not CallLayerConformance.make_refusing
        return CallLayerSubject(
            self.plugin_class,
            self.plugin_class.__name__,
            dict(self.params or {}),
            refusing=refusing if refuses else None,
            timeout_s=self.timeout_s,
        )
