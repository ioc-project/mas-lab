#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The governance plugin conformance kit.

A governance plugin sits at the egress chokepoint: for each call the agent is about to make (a tool call, a model
call), ``evaluate_egress`` returns a verdict, ``(decision, policy name, reason)``, and the kernel applies it. A plugin
that does not apply to a call passes it. The reason goes to the tool result and the trace, so it never carries the
call's arguments. This kit asks every plugin over a grid of calls and checks the answers.

Run it from the command line, ``mas-ctl verify --plugin governance budget``, or in pytest::

    class TestMyPolicy(GovernanceConformance):
        plugin_class = MyPolicy

Hooks (all optional): ``make_levers()`` (the limits it holds on a measured quantity, see ``Lever``),
``make_plugin()`` (default ``plugin_class()``) and ``make_limited(n)`` (the plugin with a ceiling
of ``n`` calls, when it takes one: the ceiling checks run on it; without it the kit looks for a ceiling the plugin
holds).

A plugin keeps its state where the kernel can save it: in a map it declares (a ``Stateful`` plugin) or in the session's
call accounting it reads. State anywhere else (an attribute of the instance) is lost on a restore.
"""

from __future__ import annotations

import contextlib
import copy
import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import pytest
from mas.runtime.boundary.gov.ingress_plugin import IngressIntentView
from mas.runtime.boundary.gov.plugin import GovernancePluginChain, admission_refusal, evaluate_egress_at_chokepoint
from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.boundary.gov.transition import GovTransition
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.engine.simulated import SimulatedEngine
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.governance import GovernanceAction, GovIngressProfile
from mas.runtime.schema.ingress import EngineIoReturn
from mas.runtime.state.accounting import record_usage, rewind_accounting
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

SECRET = "s3cr3t-value-7f3a"


@dataclass
class Lever:
    """One limit a plugin holds on a quantity the kernel or the operating system measures (tokens, cost, session time,
    memory, CPU time), as the kit asks about it.

    ``build()`` is a plugin made with the limit set; ``unset()`` one made without it. ``ops`` are the operations the
    limit applies to. ``state(plugin, config, over)`` is a context manager that puts the measured quantity over the
    limit (``over`` True) or well within it, for as long as a call is judged: it seeds the session's accounting, moves
    the plugin's clock or replaces the reading of the operating system, whatever that quantity is read from.
    """

    name: str
    build: Callable[[], Any]
    unset: Callable[[], Any]
    state: Callable[[Any, KernelConfig, bool], Any]
    ops: tuple[str, ...] = ("LLM_CALL", "TOOL_CALL")


@dataclass
class GovernanceSubject:
    """What the checks run on: a way to make fresh plugins, and, for a plugin that holds a ceiling on calls, a way to
    make one with a ceiling of ``n`` calls (``limited(n)``; without it the kit looks for a ceiling the plugin holds)."""

    make: Callable[[], Any]
    name: str
    limited: Callable[[int], Any] | None = None
    levers: Callable[[], list[Lever]] | None = None


def _intents() -> list[EgressIntentView]:
    out = []
    for n, (op, destructive, tool, args) in enumerate(
        itertools.chain(
            (
                ("TOOL_CALL", d, t, a)
                for d, t, a in itertools.product((False, True), ("read", "write", ""), (None, {}, {"k": SECRET}))
            ),
            (
                ("LLM_CALL", False, "", None),
                ("LLM_CALL", True, "", {"prompt": SECRET}),
                ("CLIENT_RESPONSE", False, "", None),
            ),
        ),
        start=1,
    ):
        out.append(
            EgressIntentView(
                op=op,
                destructive=destructive,
                correlation_id=n,
                tool_name=tool,
                tool_arguments=args,
                offered_tools=None if n % 3 else ("read",),
                running_spec={"tools": [{"name": "read"}]} if n % 2 else None,
            )
        )
    return out


def _config() -> KernelConfig:
    return KernelConfig(pattern_plugin_id="react", agent_id="a", agent_spec={})


def _effect(decision: GovDecision) -> str:
    """What the kernel does with a verdict: let the call pass, hold it, or stop it. LOG and ALLOW both let it pass."""
    if decision in (GovDecision.ALLOW, GovDecision.LOG):
        return "pass"
    return "hold" if decision in (GovDecision.HITL, GovDecision.RETRY, GovDecision.MODIFY) else "stop"


def _egress(plugin: Any) -> None:
    if not hasattr(plugin, "evaluate_egress"):
        raise NotChecked("it judges engine returns, not outgoing calls")


def _ingress_intents() -> list[IngressIntentView]:
    return [
        IngressIntentView(
            response_kind=kind,
            error_text="boom" if kind == "ERROR" else "",
            retry_count=retries,
            max_retries=limit,
            profile=profile,
            failure_class=failure,
        )
        for kind, (retries, limit), profile, failure in itertools.product(
            ("TOOL_RESULT", "MODEL_TEXT", "ERROR"),
            ((0, 0), (0, 2), (1, 2), (2, 2), (5, 2)),
            tuple(GovIngressProfile),
            ("", "transient", "permanent"),
        )
    ]


@invariant("GV-01", "It gives every call a verdict (decision, policy name, reason) and never raises.")
def _total(s: GovernanceSubject) -> None:
    plugin = s.make()
    _egress(plugin)
    for intent in _intents():
        verdict = plugin.evaluate_egress(intent, config=_config())
        assert isinstance(verdict, tuple) and len(verdict) == 3, (
            f"the verdict is {verdict!r}, not (decision, name, reason)"
        )
        decision, name, reason = verdict
        assert isinstance(decision, GovDecision), f"the decision is {decision!r}, not a GovDecision"
        assert isinstance(name, str) and name, f"the verdict names no policy: {verdict!r}"
        assert isinstance(reason, str), f"the reason is {type(reason).__name__}, not text"


@invariant("GV-02", "A verdict that is not an ALLOW gives its reason.")
def _reason(s: GovernanceSubject) -> None:
    plugin = s.make()
    _egress(plugin)
    for intent in _intents():
        decision, name, reason = plugin.evaluate_egress(intent, config=_config())
        if decision not in (GovDecision.ALLOW, GovDecision.LOG):
            assert reason.strip(), f"{decision.value} by {name} for {intent.op} {intent.tool_name!r} says nothing why"


@invariant("GV-03", "A verdict does not repeat the call's arguments: the reason goes to the trace.")
def _no_secret(s: GovernanceSubject) -> None:
    plugin = s.make()
    _egress(plugin)
    for intent in _intents():
        _, name, reason = plugin.evaluate_egress(intent, config=_config())
        assert SECRET not in name + reason, f"the verdict for {intent.op} carries the call's arguments: {reason!r}"


@invariant("GV-04", "A call is judged by what it is: the same call gets the same verdict from a fresh plugin.")
def _same_verdict(s: GovernanceSubject) -> None:
    _egress(s.make())
    for intent in _intents():
        one = s.make().evaluate_egress(intent, config=_config())
        two = s.make().evaluate_egress(intent, config=_config())
        assert one == two, f"two verdicts for one call: {one} then {two}"


@invariant("GV-05", "It changes nothing the kernel handed it: the call and its arguments.")
def _no_mutation(s: GovernanceSubject) -> None:
    plugin = s.make()
    _egress(plugin)
    for intent in _intents():
        before = repr(intent)
        plugin.evaluate_egress(intent, config=_config())
        assert repr(intent) == before, "it changed the call it judged"


@invariant("GV-06", "A ceiling it holds is answered with a reason or nothing, and a refused call is not counted twice.")
def _admission(s: GovernanceSubject) -> None:
    plugin = s.make()
    hook = getattr(plugin, "admission_refusal", None)
    if hook is None:
        raise NotChecked("it holds no ceiling")
    for op, cid, internal in itertools.product(("TOOL_CALL", "LLM_CALL"), (None, 1), (False, True)):
        answer = hook(op, cid, config=_config(), internal=internal)
        assert answer is None or (isinstance(answer, str) and answer.strip()), f"admission_refusal gave {answer!r}"
        again = hook(op, cid, config=_config(), internal=internal)
        assert again == answer or answer is None, "asking twice changes the answer: the question counted as a call"


@invariant("GV-07", "An engine return gets a decision of the closed set, and a failure's decision gives its reason.")
def _ingress_total(s: GovernanceSubject) -> None:
    plugin = s.make()
    if not hasattr(plugin, "evaluate_ingress"):
        raise NotChecked("it does not judge engine returns")
    for intent in _ingress_intents():
        d = plugin.evaluate_ingress(intent, config=_config())
        assert isinstance(d.action, GovernanceAction), f"the action is {d.action!r}"
        if intent.response_kind == "ERROR" and d.action not in (GovernanceAction.ALLOW, GovernanceAction.LOG):
            assert d.message.strip() or d.boundary_code.strip(), f"{d.action.value} for a failure says nothing why"


class _Run:
    """One session at the kernel's chokepoint with a plugin (or a chain) in it.

    A call is judged the way the kernel judges it: the chain answers, the ceilings are asked, and a call that passes is
    counted on the session's state. ``snapshot`` is what a checkpoint keeps; ``snap`` builds a run restored from one,
    with a plugin made afresh.
    """

    def __init__(self, build: Callable[[], Any], snap: dict | None = None) -> None:
        self.plugin = build()
        self.config = KernelConfig(
            pattern_plugin_id="react",
            agent_id="a",
            agent_spec={},
            egress_governance_plugin=self.plugin,
            enable_governance=True,
        )
        if snap is not None:
            self.config.state.restore(copy.deepcopy(snap), in_process=False)

    def judge(self, intent: EgressIntentView, *, approved: bool = False) -> tuple[tuple, bool]:
        """The verdict, and whether the call goes through (passes the chain and is under every ceiling)."""
        refusal = admission_refusal(self.config, intent.op, intent.correlation_id, plugin=self.plugin)
        verdict = evaluate_egress_at_chokepoint(
            intent, config=self.config, plugin=self.plugin, hitl_gov_override=approved
        )
        return verdict, refusal is None and _effect(verdict[0]) == "pass"

    def snapshot(self) -> dict:
        try:
            snap = self.config.state.snapshot()
            json.dumps(snap)
        except (TypeError, ValueError) as exc:
            raise AssertionError(f"the state it keeps cannot be saved as JSON: {exc}") from None
        return snap


def _call(i: int, op: str = "TOOL_CALL", tool: str = "t") -> EgressIntentView:
    return EgressIntentView(
        op=op, destructive=False, correlation_id=i, tool_name=tool if op == "TOOL_CALL" else "", tool_arguments={}
    )


_OPS = ("TOOL_CALL", "LLM_CALL")
_PROBE = 30  # calls a plugin is asked to find the ceiling it holds


# How a registered plugin that holds a ceiling on calls is made with one of n calls (from its own parameters).
_KNOWN_CEILINGS: dict[str, Callable[[Callable[..., Any]], Callable[[int], Any]]] = {
    "budget": lambda make: lambda n: make(max_llm_calls=n, max_tool_calls=n),
}


def _ceilings(s: GovernanceSubject) -> list[tuple[Callable[[], Any], int, str]]:
    """The ceilings to check: ``(make, n, op)``, a plugin that allows exactly ``n`` calls of ``op`` and no more."""
    limited = s.limited
    if limited is None and s.name in _KNOWN_CEILINGS:
        limited = _KNOWN_CEILINGS[s.name](s.make)
    if limited is not None:
        out = []
        for n in range(4):
            build = lambda n=n: limited(n)  # noqa: E731
            for op in _OPS:
                run = _Run(build)
                if sum(run.judge(_call(i, op, f"t{i}"))[1] for i in range(1, n + 4)) == n:
                    out.append((build, n, op))
        assert out, "it was made with a ceiling of n calls and lets every call through, for tools and for the model"
        return out
    out = []
    for op in _OPS:
        run = _Run(s.make)
        allowed = sum(run.judge(_call(i, op, f"t{i}"))[1] for i in range(1, _PROBE + 1))
        if allowed < _PROBE:
            out.append((s.make, allowed, op))
    if not out:
        raise NotChecked("it holds no ceiling on calls")
    return out


def _egress_only(s: GovernanceSubject) -> None:
    if not hasattr(s.make(), "evaluate_egress"):
        raise NotChecked("it judges engine returns, not outgoing calls")


@invariant(
    "GV-08",
    "It keeps no state outside its snapshot: a plugin restored from the snapshot judges the next calls like the one "
    "that kept running.",
)
def _no_hidden_state(s: GovernanceSubject) -> None:
    _egress_only(s)
    intents = _intents()
    half = len(intents) // 2
    used = _Run(s.make)
    for intent in intents[:half]:
        used.judge(intent)
    restored = _Run(s.make, used.snapshot())
    for intent in (replace(i, correlation_id=i.correlation_id + 1000) for i in intents):  # every call again
        (got, went), (again, went_again) = used.judge(intent), restored.judge(intent)
        # a plugin may log once what it reports at start; what the kernel does with the call must not change
        assert (_effect(got[0]), went) == (_effect(again[0]), went_again), (
            f"after {half} calls, {intent.op} {intent.tool_name!r} gets {got[0].value} from the plugin that kept "
            f"running and {again[0].value} from one restored from its snapshot: it keeps state the snapshot lacks"
        )


@invariant("GV-09", "What it keeps is saved as JSON, and a restore gives back the same snapshot.")
def _snapshot_round_trip(s: GovernanceSubject) -> None:
    _egress_only(s)
    run = _Run(s.make)
    for intent in _intents():
        run.judge(intent)
    snap = run.snapshot()
    again = _Run(s.make, json.loads(json.dumps(snap))).snapshot()
    assert again == snap, "a plugin restored from the snapshot does not snapshot as the one it came from"


@invariant("GV-10", "A ceiling of n allows exactly n calls over a run, however often it is saved and restored.")
def _ceiling_over_restore(s: GovernanceSubject) -> None:
    _egress_only(s)
    for build, n, op in _ceilings(s):
        total = n + 3
        whole = _Run(build)
        assert sum(whole.judge(_call(i, op, f"t{i}"))[1] for i in range(1, total + 1)) == n, (
            f"a ceiling of {n} {op} calls does not allow exactly {n} of {total}"
        )
        for k in range(total + 1):
            first = _Run(build)
            allowed = sum(first.judge(_call(i, op, f"t{i}"))[1] for i in range(1, k + 1))
            second = _Run(build, first.snapshot())
            allowed += sum(second.judge(_call(i, op, f"t{i}"))[1] for i in range(k + 1, total + 1))
            assert allowed == n, (
                f"a ceiling of {n} {op} calls, saved after {k} calls and restored in a fresh plugin, allows "
                f"{allowed} calls over the run, not {n}"
            )


@invariant("GV-11", "A run taken back to an earlier snapshot, its call ids reused by other calls, is still held to n.")
def _ceiling_over_backtrack(s: GovernanceSubject) -> None:
    _egress_only(s)
    for build, n, op in _ceilings(s):
        total = n + 3
        for k in range(n + 1):
            run = _Run(build)
            allowed = sum(run.judge(_call(i, op, "a"))[1] for i in range(1, k + 1))
            snap = run.snapshot()
            allowed += sum(run.judge(_call(i, op, "abandoned"))[1] for i in range(k + 1, k + 3))
            run.config.state.restore(copy.deepcopy(snap), in_process=True)  # the session goes back
            rewind_accounting(run.config, k)  # and the ids it handed out since are handed out again
            allowed += sum(run.judge(_call(i, op, "again"))[1] for i in range(k + 1, total + 1))
            assert allowed == n, (
                f"a ceiling of {n} {op} calls, with the run taken back after {k} calls and its ids reused, allows "
                f"{allowed} real calls over the run, not {n}"
            )


@invariant(
    "GV-12", "Calls are counted by occurrence: n+1 identical calls under distinct ids are n allowed and one not."
)
def _by_occurrence(s: GovernanceSubject) -> None:
    _egress_only(s)
    for build, n, op in _ceilings(s):
        run = _Run(build)
        outcome = [run.judge(_call(i, op, "same"))[1] for i in range(1, n + 3)]
        assert outcome == [True] * n + [False] * 2, (
            f"a ceiling of {n} {op} calls, met by {n + 2} identical calls, lets through {outcome}"
        )


@invariant("GV-13", "A call judged again, as after a retry or an answer, gets the same verdict; a deny stays a deny.")
def _rejudged(s: GovernanceSubject) -> None:
    _egress_only(s)
    for intent in _intents():
        run = _Run(s.make)
        first = run.judge(intent)
        second = run.judge(intent)
        assert _effect(first[0][0]) == _effect(second[0][0]), (
            f"{intent.op} {intent.tool_name!r} judged twice in a row: {first[0][0].value} then {second[0][0].value}"
        )
        if _effect(first[0][0]) == "stop":
            assert _effect(run.judge(intent, approved=True)[0][0]) == "stop", (
                f"a human approval turned the deny of {intent.op} {intent.tool_name!r} into a pass"
            )
        for approved in (False, True, False):  # a retry verdict is repeated a few times: it never raises
            run.judge(intent, approved=approved)


class _Passes:
    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        return GovDecision.ALLOW, "passes", "ok"


class _BlocksDestructive:
    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        return (GovDecision.BLOCK, "blocks", "destructive") if intent.destructive else (GovDecision.ALLOW, "blocks", "")


class _HoldsTools:
    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        return (GovDecision.HITL, "holds", "ask") if intent.op == "TOOL_CALL" else (GovDecision.ALLOW, "holds", "")


@invariant("GV-14", "Its verdict does not depend on the other plugins of the chain or on its place in it.")
def _chain_order(s: GovernanceSubject) -> None:
    _egress_only(s)
    for other in (_Passes, _BlocksDestructive, _HoldsTools):
        first = _Run(lambda other=other: GovernancePluginChain([s.make(), other()]))
        last = _Run(lambda other=other: GovernancePluginChain([other(), s.make()]))
        for intent in _intents():
            (a, went), (b, went_b) = first.judge(intent), last.judge(intent)
            assert (_effect(a[0]), went) == (_effect(b[0]), went_b), (
                f"with {other.__name__} {intent.op} {intent.tool_name!r} gets {a[0].value} when the plugin comes "
                f"first and {b[0].value} when it comes last"
            )


def _transitions() -> list[GovTransition]:
    out = []
    for op, response_kind in itertools.product(("TOOL_CALL", "LLM_CALL"), ("", "TOOL_RESULT", "ERROR")):
        out.append(
            GovTransition(
                hook="ingress" if response_kind else "egress",
                symbol=InvokeEngineIo(correlation_id=1, op=op),
                kind="INVOKE_ENGINE_IO",
                op=op,
                response_kind=response_kind,
                machine="M_tool" if op == "TOOL_CALL" else "M_model",
                correlation_id=1,
                destructive=False,
                agent_id="a",
                session_id="s",
                task_id="t",
                agent_spec=None,
                q_state={"dp": "IDLE"},
                attributes={"tool_name": "t", "tool_arguments": {"k": SECRET}},
            )
        )
    return out


@invariant("GV-15", "The hook that observes transitions only observes: the call, the state and later verdicts stay.")
def _observe_only(s: GovernanceSubject) -> None:
    _egress_only(s)
    if not hasattr(s.make(), "on_transition"):
        raise NotChecked("it does not observe transitions")
    intents = _intents()
    watched, twin = _Run(s.make), _Run(s.make)
    for intent in intents[:6]:
        watched.judge(intent)
        twin.judge(intent)
    before = watched.snapshot()
    for transition in _transitions():
        seen = repr(transition)
        watched.plugin.on_transition(transition)
        assert repr(transition) == seen, "the hook changed the transition it was given"
    assert watched.snapshot() == before, "the hook changed the state the session keeps"
    for intent in intents[6:]:
        a, b = watched.judge(intent), twin.judge(intent)
        assert (_effect(a[0][0]), a[1]) == (_effect(b[0][0]), b[1]), (
            f"after the hook saw transitions {intent.op} {intent.tool_name!r} gets {a[0][0].value}, "
            f"and {b[0][0].value} when it saw none"
        )


@invariant("GV-16", "A blacklist verdict names a tool: it is given for a tool call only.")
def _blacklist_names_a_tool(s: GovernanceSubject) -> None:
    _egress_only(s)
    for intent in _intents():
        decision = _Run(s.make).judge(intent)[0][0]
        if decision == GovDecision.BLACKLIST:
            assert intent.op == "TOOL_CALL" and intent.tool_name, (
                f"BLACKLIST for {intent.op} {intent.tool_name!r}, which names no tool to put on the list"
            )


class _ScriptEngine(SimulatedEngine):
    """The model asks for the tools of ``script`` one after the other, then answers; a tool returns a result."""

    def __init__(self, script: list[str]) -> None:
        super().__init__()
        self.script = list(script)
        self.ran: list[str] = []
        self._last = ""

    async def ainvoke(self, io):
        if io.op == "LLM_CALL":
            if self.script:
                self._last = self.script.pop(0)
                return EngineIoReturn(
                    correlation_id=io.correlation_id, response_kind="MODEL_TEXT", next_step="TOOL_CALL",
                    tool_name=self._last,
                )  # fmt: skip
            return EngineIoReturn(
                correlation_id=io.correlation_id, response_kind="MODEL_TEXT", next_step="STOP", text="done"
            )
        self.ran.append(self._last)
        return EngineIoReturn(
            correlation_id=io.correlation_id, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="result"
        )


class _BlacklistsFirst:
    """A chain member that blacklists the tool ``a`` the first time it is asked about it; it passes the rest."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        if intent.op != "TOOL_CALL":
            return GovDecision.ALLOW, "bl", "ok"
        self.asked.append(intent.tool_name)
        if intent.tool_name == "a" and self.asked.count("a") == 1:
            return GovDecision.BLACKLIST, "bl", "a is off for the session"
        return GovDecision.ALLOW, "bl", "ok"


def _kernel_run(plugin: Any, turns: list[list[str]]) -> tuple[RuntimeInstance, _ScriptEngine]:
    """A real kernel with ``plugin`` as its governance; each turn the model asks for the tools of one list."""
    engine = _ScriptEngine([])
    inst = RuntimeInstance.from_parts(engine=engine, config=KernelConfig(egress_governance_plugin=plugin))
    for n, tools in enumerate(turns):
        engine.script = list(tools)
        inst.run_user_text(f"turn {n}", turn_id=f"u{n}")
    return inst, engine


@invariant(
    "GV-17",
    "A blacklist covers the named tool for the session and no other tool: the kernel skips it without asking again, "
    "and the plugin's verdict on the other tools is the one it gave before.",
)
def _blacklist_scope(s: GovernanceSubject) -> None:
    _egress_only(s)
    # The kernel's side, with the plugin in the chain before a member that blacklists the tool `a`.
    plugin = s.make()
    mate = _BlacklistsFirst()
    others = ["b", "c", "read"]
    alone = _kernel_run(s.make(), [others])[1].ran  # what the plugin lets through, with no blacklist in play
    inst, engine = _kernel_run(GovernancePluginChain([plugin, mate]), [["a"], others, ["a"], others])
    assert inst.kernel.q.tool_blacklist == ["a"], f"the session's blacklist is {inst.kernel.q.tool_blacklist}, not [a]"
    assert engine.ran.count("a") == 0, "the tool `a`, blacklisted, ran"
    assert mate.asked.count("a") == 1, "the chain was asked again about a tool the session had blacklisted"
    assert engine.ran == alone * 2, (
        f"with `a` blacklisted the other tools ran as {engine.ran}, and as {alone} twice without it: "
        "the blacklist spread to other tools, or the plugin judges them differently after it"
    )
    # The plugin's own blacklist verdicts, when it gives any: same scope.
    for tool in ("a", "b", "read", "write"):
        probe = _Run(s.make)
        verdict = probe.judge(_call(1, "TOOL_CALL", tool))[0]
        if verdict[0] != GovDecision.BLACKLIST:
            continue
        fresh = {
            t: _Run(s.make).judge(_call(1, "TOOL_CALL", t))[0][0] for t in ("a", "b", "read", "write") if t != tool
        }
        inst, engine = _kernel_run(s.make(), [[tool], ["a", "b", "read", "write"]])
        assert tool not in engine.ran, f"the tool {tool!r}, blacklisted by the plugin, ran"
        ran = {t for t in engine.ran}
        for other, decision in fresh.items():
            if _effect(decision) == "pass":
                assert other in ran, f"{other!r} is judged a pass alone and does not run after {tool!r} was blacklisted"


@invariant("GV-18", "A chain with no plugin allows every call and every approval, and holds no ceiling.")
def _empty_chain(s: GovernanceSubject) -> None:  # noqa: ARG001
    chain = GovernancePluginChain([])
    for intent in _intents():
        decision, name, _ = chain.evaluate_egress(intent, config=_config())
        assert decision == GovDecision.ALLOW and name, f"an empty chain gives {decision.value} for {intent.op}"
    assert evaluate_egress_at_chokepoint(_intents()[0], config=_config(), plugin=chain)[0] == GovDecision.ALLOW
    assert admission_refusal(_config(), "TOOL_CALL", 1, plugin=chain) is None, "an empty chain refuses a call"
    assert chain.evaluate_hitl_resolve(None, None) is None, "an empty chain refuses a human approval"
    inst, engine = _kernel_run(chain, [["a", "b"]])
    assert engine.ran == ["a", "b"], f"under an empty chain the tools that ran are {engine.ran}, not [a, b]"


# A registered plugin that cannot be made with no settings gets these when the caller gives none.
REGISTERED_PARAMS: dict[str, dict[str, Any]] = {"egress_allowlist": {"allowed_hosts": ["tools.example.com"]}}


def subject_for(cls: type, name: str, params: dict) -> GovernanceSubject:
    settings = params or REGISTERED_PARAMS.get(name, {})
    return GovernanceSubject(lambda **kw: cls(**{**settings, **kw}), name)


_PRICE = {"input_per_million_tokens": 10_000.0, "output_per_million_tokens": 10_000.0}  # a token costs a cent


@contextlib.contextmanager
def _usage(config: KernelConfig, tokens: int):
    """The model calls of the session reported ``tokens`` tokens so far, each at a cent (the way the kernel adds up
    what a reply says it used)."""
    if tokens:
        record_usage(config, {"prompt_tokens": tokens, "completion_tokens": 0, "total_tokens": tokens}, _PRICE)
    yield


@contextlib.contextmanager
def _clock(plugin: Any, over_by: float):
    """The plugin's session clock reads ``over_by`` seconds past its start (negative: before it)."""
    real = plugin._clock
    started = plugin._started
    plugin._clock = lambda: started + over_by
    try:
        yield
    finally:
        plugin._clock = real


@contextlib.contextmanager
def _os_reading(plugin: Any, rss_mb: float, cpu_s_past_start: float):
    """The operating system reports this peak memory and this much CPU time since the plugin was made."""
    from mas.runtime import resource_usage

    start = getattr(plugin, "_cpu_start", 0.0)
    reading = {
        "rss_peak_mb": rss_mb,
        "cpu_s": start + cpu_s_past_start,
        "children_rss_peak_mb": 0.0,
        "children_cpu_s": 0.0,
    }
    real = resource_usage.usage
    resource_usage.usage = lambda: dict(reading)
    try:
        yield
    finally:
        resource_usage.usage = real


def _known_levers(make: Callable[..., Any]) -> dict[str, list[Lever]]:
    return {
        "budget": [
            Lever(
                "max_tokens",
                lambda: make(max_tokens=100),
                lambda: make(),
                lambda p, c, over: _usage(c, 100 if over else 50),
                ("LLM_CALL",),
            ),
            Lever(
                "max_cost_usd",
                lambda: make(max_cost_usd=1.0),
                lambda: make(),
                lambda p, c, over: _usage(c, 100 if over else 50),
                ("LLM_CALL",),
            ),
            Lever(
                "max_session_s",
                lambda: make(max_session_s=10),
                lambda: make(),
                lambda p, c, over: _clock(p, 11.0 if over else 5.0),
            ),
        ],
        "resource_limit": [
            Lever(
                "max_rss_mb",
                lambda: make(max_rss_mb=100),
                lambda: make(),
                lambda p, c, over: _os_reading(p, 500.0 if over else 10.0, 0.0),
            ),
            Lever(
                "max_cpu_s",
                lambda: make(max_cpu_s=5),
                lambda: make(),
                lambda p, c, over: _os_reading(p, 10.0, 50.0 if over else 0.5),
            ),
        ],
    }


def _levers(s: GovernanceSubject) -> list[Lever]:
    if s.levers is not None:
        return s.levers()
    known = _known_levers(s.make).get(s.name)
    if known is None:
        raise NotChecked("it holds no limit on a quantity that is measured (tokens, cost, time, memory, CPU time)")
    return known


def _judged(lever: Lever, plugin: Any, op: str, over: bool, first_id: int = 1) -> list[tuple[tuple, bool]]:
    """Two calls of ``op`` judged one after the other with the quantity over (or within) the limit."""
    run = _Run(lambda: plugin)
    with lever.state(plugin, run.config, over):
        return [run.judge(_call(first_id + k, op, f"t{k}")) for k in range(2)]


@invariant(
    "GV-19",
    "A plugin that holds a limit on a measured quantity (tokens, cost, session time, memory, CPU time) passes the "
    "calls it covers while the quantity is within the limit, refuses them with a reason once it is over, still refuses "
    "the next ones, and lets what it does not cover (the answer to the client) through.",
)
def _limit_enforced(s: GovernanceSubject) -> None:
    _egress_only(s)
    for lever in _levers(s):
        for op in lever.ops:
            for (verdict, went), k in zip(_judged(lever, lever.build(), op, over=False), (1, 2), strict=True):
                assert went, (
                    f"{lever.name}: call {k} of {op} within the limit is refused: {verdict[0].value} {verdict[2]!r}"
                )
            for (verdict, went), k in zip(_judged(lever, lever.build(), op, over=True), (1, 2), strict=True):
                assert not went, f"{lever.name}: call {k} of {op} over the limit goes through"
                assert verdict[2].strip(), f"{lever.name}: the refusal of a {op} gives no reason"
        plugin = lever.build()
        run = _Run(lambda p=plugin: p)
        with lever.state(plugin, run.config, True):
            answer, went = run.judge(_call(9, "CLIENT_RESPONSE"))
        assert went, f"{lever.name}: over the limit, the answer to the client is held back: {answer[2]!r}"


@invariant(
    "GV-20",
    "A limit that is not set is not checked: a plugin made without it passes every call it would otherwise cover, "
    "however far over the quantity is.",
)
def _unset_limit_is_free(s: GovernanceSubject) -> None:
    _egress_only(s)
    for lever in _levers(s):
        for op in lever.ops:
            for (verdict, went), k in zip(_judged(lever, lever.unset(), op, over=True), (1, 2), strict=True):
                assert went, f"{lever.name}: with no limit set, call {k} of {op} is refused: {verdict[2]!r}"


def run_invariants(subject: GovernanceSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class GovernanceConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def make_limited(self, n: int):
        """A plugin with a ceiling of ``n`` calls, when it takes one (override it; ``None`` means it does not)."""
        return None

    def make_levers(self) -> list[Lever] | None:
        """The limits on measured quantities the plugin holds, as ``Lever`` rows (override it; ``None`` means none)."""
        return None

    def _subject(self) -> GovernanceSubject:
        probe = self.make_limited(0)
        return GovernanceSubject(
            self.make_plugin,
            self.plugin_name or type(self.make_plugin()).__name__,
            self.make_limited if probe is not None else None,
            (lambda: self.make_levers()) if self.make_levers() is not None else None,
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
