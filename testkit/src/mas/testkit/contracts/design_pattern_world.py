#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The scripted world the design pattern kit runs a pattern in: engines, governance doubles, scenarios, a recorder.

A scenario is a generator of ``(instance, trace)``, one pair per feed. ``SCENARIOS`` are well-behaved worlds (a tool
call, a hold, a pause); ``HOSTILE`` are worlds that try to make a pattern loop, crash or apply a message it should
refuse (a model that always asks for a tool, a provider that never recovers, replies drawn at random from a corpus of
empty, huge, malformed and out-of-phase ones).
"""

from __future__ import annotations

import asyncio
import itertools
import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.contracts.governance import IngressGovDecision
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.edge.gov_chain import RegisteredIngressPlugin
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.kernel.state import DpState
from mas.runtime.machines.gov import gov_first_hold_id
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import EngineIoReturn, HitlResolve, OperatorSteerReceived, ToolCallSpec

CEILING = 60  # the dispatch ceiling a production run sets (max_auto_steps) in the hostile scenarios
CALL_LIMIT = 120  # engine calls in one scenario; past it the engine ends the turn and says so (``exceeded``)

_TEXTS = ["", "APPROVED", "REJECTED", "yes", "no", '{"verdict": "reject"}', "null", "x" * 5000, "\x00", "answer"]


@dataclass
class Subject:
    """What the checks run on: a way to make fresh patterns, the id and spec to configure the kernel with."""

    make: Callable[[], Any]
    name: str
    spec: dict
    bad_params: list[dict] | None = None
    on_step: Callable[[Any, int], None] | None = None  # called after every recorded step: (instance, step count)
    target: str | None = None  # how a child process finds the class (module:Class), for the checks that need one
    model: str | None = None  # the reference schedule it follows (react, single_pass, cot), when it has one
    reply: str | None = (
        None  # what the simulated model answers when it is done (a pattern that reads JSON gives its own)
    )
    first_reply: str | None = None  # what the model says with its first tool call of a turn (a pattern that plans)
    max_rounds: int | None = None  # the most model calls one turn may make, when the pattern declares a round bound
    now: list = field(default_factory=lambda: [1000.0])  # the injected clock: ``now[0]`` seconds, moved by the checks


@dataclass
class Step:
    """One kernel transition as the recorder saw it."""

    event: Any
    before: DpState
    after: DpState
    egress: list
    matched: bool = False  # the event is an engine return some wait of the kernel was waiting for
    cot_pass: int = 0  # the pass counter before the step
    waits: frozenset = frozenset()  # the correlation ids the kernel waits on after the step
    tool: tuple[str, dict] | None = None  # the tool call the step asked for: (name, arguments)


class Engine(SimulatedEngine):
    """The model asks for one tool per user turn, then answers; a tool returns a result.

    ``mode``: ``ok`` (that script), ``always_tool`` (every model call asks for a tool), ``errors`` (every model call
    fails), ``fuzz`` (every reply is drawn from a corpus with ``seed``). ``fail_at`` makes the n-th model call fail
    (``fail_first`` is ``fail_at=1``). ``steer`` (``preempt`` or ``replace``) has an operator steer the first model call
    while it runs: the driver cancels it and feeds the steer as it does for a live one.
    """

    def __init__(
        self, *, fail_first: bool = False, mode: str = "ok", seed: int = 0, fail_at: int = 0, steer: str = ""
    ) -> None:
        super().__init__()
        self.fail_at = fail_at or (1 if fail_first else 0)
        self.failed = False
        self.steer = steer
        self.steered = False
        self.mode = mode
        self.rng = random.Random(seed)
        self.llm_calls = 0
        self.calls = 0
        self.exceeded = False
        self.asked_tool = False
        self.tools_run = 0
        self.reply = "answer"
        self.first_reply = ""

    def reset_turn_state(self) -> None:
        self.asked_tool = False

    def _fuzz(self, cid: int, op: str) -> EngineIoReturn:
        r = self.rng
        text = r.choice(_TEXTS)
        if r.random() < 0.2:
            return EngineIoReturn(
                correlation_id=cid,
                response_kind="ERROR",
                next_step="STOP",
                text="down",
                failure_class=r.choice(["transient", "permanent", ""]),
            )
        if op != "LLM_CALL":
            return EngineIoReturn(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text=text)
        step = r.choice(["STOP", "STOP", "TOOL_CALL", "DELEGATE", "LLM_CALL"])
        return EngineIoReturn(
            correlation_id=cid,
            response_kind="MODEL_TEXT",
            next_step=step,
            tool_name=r.choice(["t", "zz", ""]) if step == "TOOL_CALL" else "",
            text=text,
        )

    async def ainvoke(self, io):
        cid = io.correlation_id
        self.calls += 1
        if self.calls > CALL_LIMIT:
            self.exceeded = True
            return EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text="limit")
        if self.steer and io.op == "LLM_CALL" and not self.steered:
            self.steered = True
            await _steer_now(self.steer)
        if io.op != "LLM_CALL":
            self.tools_run += 1
        if self.mode == "fuzz":
            return self._fuzz(cid, io.op)
        if io.op == "LLM_CALL":
            self.llm_calls += 1
            if self.mode == "errors" or (self.fail_at and self.llm_calls == self.fail_at):
                self.failed = True
                return EngineIoReturn(
                    correlation_id=cid,
                    response_kind="ERROR",
                    next_step="STOP",
                    text="provider down",
                    failure_class="transient",
                )
            if self.mode == "always_tool" or not self.asked_tool:
                self.asked_tool = True
                return EngineIoReturn(
                    correlation_id=cid,
                    response_kind="MODEL_TEXT",
                    next_step="TOOL_CALL",
                    tool_name="t",
                    text=self.first_reply,
                )
            return EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text=self.reply)
        return EngineIoReturn(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="result")


STEER_SESSION = "kit-steer"  # the session a steered turn runs under (the driver keys a cancelled call by it)
PARTIAL = "partial words "  # what the model had said when it was steered


async def _steer_now(mode: str) -> None:
    """An operator steers the model call that is running: what ``steer`` does through the control contract."""
    from mas.runtime.driver import inflight

    inflight.append_partial(STEER_SESSION, PARTIAL)
    request = inflight.request_preempt if mode == "preempt" else inflight.request_replace
    request(STEER_SESSION, "steer text", sender="user")
    await asyncio.sleep(0)  # the cancellation lands here


def clear_steer() -> None:
    """Forget a steer the driver did not take (a turn that ended first)."""
    from mas.runtime.driver import inflight

    store = inflight.store
    for table in (store.preempts, store.replaces, store.partials, store.tasks):
        table.pop(STEER_SESSION, None)


class BatchEngine(Engine):
    """The model asks for three tools in one reply, then answers."""

    async def ainvoke(self, io):
        if io.op == "LLM_CALL" and not self.asked_tool:
            self.asked_tool = True
            self.llm_calls += 1
            self.calls += 1
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="MODEL_TEXT",
                next_step="PARALLEL_TOOL_CALLS",
                parallel_tools=tuple(ToolCallSpec(tool_name=n) for n in ("a", "b", "c")),
                offered_tools=["a", "b", "c"],
            )
        return await super().ainvoke(io)


class HoldTools:
    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        if intent.op == "TOOL_CALL":
            return GovDecision.HITL, "hold", "ask"
        return GovDecision.ALLOW, "hold", "ok"


class HoldResults:
    plugin_id = "hold-results"

    def evaluate_ingress(self, intent, *, config):  # noqa: ARG002
        if intent.response_kind == "TOOL_RESULT":
            return IngressGovDecision(action=GovernanceAction.HITL, message="hold")
        return IngressGovDecision(action=GovernanceAction.ALLOW, message="ok")


_ERROR_WORDS = {
    GovernanceAction.BLOCK: ("BLOCK_ON_ERROR", "blocks the call"),
    GovernanceAction.RETRY: ("RETRY_ON_ERROR", "retries the call"),
}


class OnError:
    """An ingress rule that answers every engine ERROR with one action (what an ingress profile did)."""

    plugin_id = "on-error"

    def __init__(self, action: GovernanceAction) -> None:
        self.action = action

    def evaluate_ingress(self, intent, *, config):  # noqa: ARG002
        if intent.response_kind == "ERROR":
            profile, verb = _ERROR_WORDS[self.action]
            return IngressGovDecision(
                action=self.action, message=f"engine returned an error; the {profile} policy {verb}"
            )
        return IngressGovDecision(action=GovernanceAction.ALLOW, message="ok")


def on_error(action: GovernanceAction) -> tuple[RegisteredIngressPlugin, ...]:
    """The ``ingress_governance_plugins`` of a kernel that answers an engine error with ``action``."""
    return (RegisteredIngressPlugin(plugin=OnError(action)),)


class RetryOnceForB:
    def __init__(self) -> None:
        self.n = 0

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        if intent.op == "TOOL_CALL" and intent.tool_name == "b":
            self.n += 1
            if self.n == 1:
                return GovDecision.RETRY, "retry", "again"
        return GovDecision.ALLOW, "retry", "ok"


class SpyEgress:
    def __init__(self) -> None:
        self.seen: list[int] = []

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        self.seen.append(intent.correlation_id)
        return GovDecision.ALLOW, "spy", "seen"


def fresh_plugin(subject: Subject, like=None):
    """A new pattern, its clock and ids pinned; ``like`` is the pattern it replaces (a restore): the ids go on."""
    plugin = subject.make()
    for name in ("_clock", "clock"):  # the one way a pattern may read time: an injected clock, pinned here
        if hasattr(plugin, name):
            setattr(plugin, name, lambda: subject.now[0])
    if hasattr(plugin, "_uuid"):  # the one way a pattern may make an id: an injected source, a counter of its own here
        ids = getattr(getattr(like, "_uuid", None), "ids", None) or itertools.count(1)
        plugin._uuid = lambda: f"00000000-0000-4000-8000-{next(ids):012d}"
        plugin._uuid.ids = ids
    return plugin


def instance(subject: Subject, *, engine: Engine | None = None, **cfg) -> RuntimeInstance:
    """A kernel under the pattern, with its steps recorded in ``inst.steps``."""
    # The kernel first loads the registered pattern ``name`` stands for (the default one for a custom class), which
    # must not judge the params of the class under test: the config gets them once the class has taken its place.
    bare = {**subject.spec, "design_pattern": {**(subject.spec.get("design_pattern") or {}), "params": {}}}
    config = KernelConfig(pattern_plugin_id=subject.name, agent_id="a", agent_spec=bare, **cfg)
    inst = RuntimeInstance.from_parts(engine=engine or Engine(), config=config)
    object.__setattr__(config, "agent_spec", subject.spec)
    if subject.reply is not None:
        inst.driver.engine.reply = subject.reply
    if subject.first_reply is not None:
        inst.driver.engine.first_reply = subject.first_reply
    inst.kernel.plugin = fresh_plugin(subject)
    if (validate := getattr(inst.kernel.plugin, "validate_params", None)) is not None:
        validate(inst.kernel.config)  # what the kernel does when it is configured
    inst.steps = []
    real = inst.kernel.transition

    def transition(event):
        q = inst.kernel.q
        before, cot_pass = q.dp, q.cot_pass
        matched = getattr(event, "correlation_id", None) in {w.correlation_id for w in q.outbound_waits}
        result = real(event)
        waits = frozenset(w.correlation_id for w in inst.kernel.q.outbound_waits)
        q = inst.kernel.q
        asked = any(isinstance(e, InvokeEngineIo) and e.op == "TOOL_CALL" for e in result.egress)
        tool = (q.pending_tool_name, dict(q.pending_tool_args or {})) if asked else None
        inst.steps.append(Step(event, before, q.dp, list(result.egress), matched, cot_pass, waits, tool))
        if subject.on_step is not None:
            subject.on_step(inst, len(inst.steps))
        return result

    inst.kernel.transition = transition
    return inst


def approve_all(inst: RuntimeInstance, trace, choice=HitlResolveChoice.ALLOW) -> Iterator:
    yield trace
    while trace.awaiting_hitl:
        trace = inst.feed(HitlResolve(request_id=gov_first_hold_id(inst.kernel.q), resolution=choice))
        yield trace


def ops(trace) -> list[str]:
    return [sym.op for step in trace.steps for sym in step.egress if isinstance(sym, InvokeEngineIo)]


def _two_turns(inst):
    yield inst, inst.run_user_text("one")
    inst.driver.engine.reset_turn_state()
    yield inst, inst.run_user_text("two", turn_id="u2")


def _plain(s: Subject):
    yield from _two_turns(instance(s))


def _hold(choice):
    def scenario(s: Subject):
        inst = instance(s, egress_governance_plugin=HoldTools(), hitl_once_per_turn=True)
        for trace in approve_all(inst, inst.run_user_text("one"), choice):
            yield inst, trace
        inst.driver.engine.reset_turn_state()
        yield inst, inst.run_user_text("two", turn_id="u2")

    return scenario


def _ingress_hold(s: Subject):
    inst = instance(
        s, hitl_on_tool_result=True, ingress_governance_plugins=(RegisteredIngressPlugin(plugin=HoldResults()),)
    )
    for trace in approve_all(inst, inst.run_user_text("one")):
        yield inst, trace
    inst.driver.engine.reset_turn_state()
    yield inst, inst.run_user_text("two", turn_id="u2")


def _error(profile):
    def scenario(s: Subject):
        yield from _two_turns(instance(s, engine=Engine(fail_first=True), ingress_governance_plugins=on_error(profile)))

    return scenario


def _steer(s: Subject):
    inst = instance(s)
    yield inst, inst.run_user_text("one")
    yield inst, inst.feed(OperatorSteerReceived(steer_id="s1", context_text="again"))


def _pause_resume(s: Subject):
    inst = instance(s, egress_governance_plugin=HoldTools())
    yield inst, inst.run_user_text("one")
    yield inst, inst.pause()
    yield inst, inst.resume()
    yield inst, inst.run_user_text("two", turn_id="u2")


def _batch(s: Subject):
    yield from _two_turns(
        instance(
            s,
            engine=BatchEngine(),
            egress_governance_plugin=RetryOnceForB(),
            parallel_tool_calls=True,
            max_gov_retries=2,
        )
    )


def _hostile(mode: str, profile=GovernanceAction.BLOCK, seed: int = 0):
    def scenario(s: Subject):
        yield from _two_turns(
            instance(
                s,
                engine=Engine(mode=mode, seed=seed),
                ingress_governance_plugins=on_error(profile),
                max_auto_steps=CEILING,
            )
        )

    return scenario


SCENARIOS: dict[str, Callable[[Subject], Iterator]] = {
    "plain": _plain,
    "hold-approve": _hold(HitlResolveChoice.ALLOW),
    "hold-block": _hold(HitlResolveChoice.BLOCK),
    "ingress-hold": _ingress_hold,
    "error-block": _error(GovernanceAction.BLOCK),
    "error-retry": _error(GovernanceAction.RETRY),
    "steer": _steer,
    "pause-resume": _pause_resume,
    "batch-retry": _batch,
}

HOSTILE: dict[str, Callable[[Subject], Iterator]] = {
    "always-tool": _hostile("always_tool"),
    "errors-block": _hostile("errors"),
    "errors-retry": _hostile("errors", GovernanceAction.RETRY),
    **{f"fuzz-{n}": _hostile("fuzz", seed=n) for n in range(1, 6)},
    **{f"fuzz-retry-{n}": _hostile("fuzz", GovernanceAction.RETRY, seed=n) for n in range(1, 3)},
}
