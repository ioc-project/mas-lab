#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The design pattern conformance kit.

A design pattern is a Mealy machine the kernel drives: it reads one ingress symbol and the product state and returns
egress symbols. This kit drives a pattern through the real driver, with scripted engines and governance doubles (see
:mod:`mas.testkit.contracts.design_pattern_world`), and checks the invariants every pattern must keep.
Two ways to run it:

* in pytest, subclass :class:`DesignPatternConformance`::

      class TestMyPattern(DesignPatternConformance):
          pattern_class = MyPattern

* from the command line: ``mas-ctl verify --plugin design_pattern my_module:MyPattern``.

A pattern is held to the invariants of the features its class declares: ``TRACE_MODEL`` (a reference schedule),
``ARMS_TIMERS``, ``STEER_MODES``, ``ROUND_BOUND``, ``SENDS_TOOL_CALLS`` and ``protocol_conformance``.

Hooks (all optional): ``make_pattern()`` (default ``pattern_class()``), ``pattern_name`` (the id the kernel is
configured with), ``spec()`` (the agent spec, with the pattern's params and two peers by default), ``bad_params``
(params the pattern must refuse at its boundary), ``model_reply`` (what the simulated model answers when it is done),
``trace_model`` (``react``, ``single_pass`` or ``cot``: the reference schedule it follows) and ``target``
(``module:Class``, how a child process finds it; the default is its class).

Every invariant is a function registered with :func:`invariant` under an id that never changes and is never reused;
the pytest mixin and the command line run the same ones.
"""

from __future__ import annotations

import ast
import copy
import inspect
import itertools
import json
import os
import random
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import MISSING, replace
from dataclasses import fields as dc_fields

import pytest
from mas.runtime.boundary.context.working_memory import WorkingMemoryStore
from mas.runtime.boundary.gov.plugin import GovernancePluginChain
from mas.runtime.engine.simulated import SimulatedEngine
from mas.runtime.kernel.coupling import GovDecision  # noqa: F401  (re-exported for pattern authors' doubles)
from mas.runtime.kernel.state import DpState, LifecycleState, QProduct, RunLedger
from mas.runtime.kernel.state_serialize import q_product_from_dict, q_product_to_dict
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.machines.gov import gov_first_hold_id
from mas.runtime.schema.egress import InvokeEngineIo, NoOp, RequestCtxAssembly
from mas.runtime.schema.governance import GovIngressProfile
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    HitlResolve,
    LifecycleAbort,
    LifecyclePause,
    OperatorSteerReceived,
    UserInputReceived,
)
from mas.testkit.contracts import dp_model
from mas.testkit.contracts.base import Applies, make_registry, run_all
from mas.testkit.contracts.design_pattern_world import (
    CEILING,
    HOSTILE,
    PARTIAL,
    SCENARIOS,
    STEER_SESSION,
    BatchEngine,
    Engine,
    HoldTools,
    SpyEgress,
    Subject,
    approve_all,
    clear_steer,
    fresh_plugin,
    instance,
    ops,
)

# What a pattern must never write: the kernel owns the lifecycle, governance, human holds and the wait table.
KERNEL_FIELDS = (
    "ctrl",
    "peers",
    "gov_state",
    "obs_state",
    "hitl_holds",
    "hitl_gov_override",
    "hitl_skip_committed",
    "hitl_block_committed",
    "hitl_tools_approved_turn",
    "hitl_results_approved_turn",
    "gov_retry_count",
    "call_cid",
    "call_slots",
    "outbound_waits",
    "inflight_correlation_ids",
    "pending_engine_correlation_id",
    "tool_blacklist",
)


WATCHDOG = 60  # seconds one hostile scenario may take


class _Hung(BaseException):
    """The watchdog fired."""


INVARIANTS, invariant = make_registry()


# ---- helpers -------------------------------------------------------------------------------------------------------


def _default(f):
    return f.default_factory() if f.default_factory is not MISSING else f.default


def _walk(s: Subject, groups=(SCENARIOS, HOSTILE)):
    """``(scenario name, instance, trace)`` for every feed of every scenario of the groups."""
    for group in groups:
        for name, scenario in group.items():
            for inst, trace in scenario(s):
                yield name, inst, trace


def _model(s: Subject) -> str | None:
    """The reference schedule the pattern follows: the one the subject is given, else the class's ``TRACE_MODEL``."""
    return s.model or getattr(type(s.make()), "TRACE_MODEL", None)


def _round_bound(s: Subject) -> int | None:
    """The round bound the pattern declares: the one the subject is given, else the class's ``ROUND_BOUND``."""
    return s.max_rounds if s.max_rounds is not None else getattr(type(s.make()), "ROUND_BOUND", None)


def declared(s: Subject) -> set[str]:
    """The optional features the pattern class declares (``TRACE_MODEL``, ``ARMS_TIMERS``, ``STEER_MODES``,
    ``ROUND_BOUND``, ``SENDS_TOOL_CALLS``, ``protocol_conformance``)."""
    cls = type(s.make())
    out = set()
    if _model(s) is not None:
        out.add("reference_schedule")
    if getattr(cls, "ARMS_TIMERS", False) is True:
        out.add("arms_timers")
    if getattr(cls, "STEER_MODES", DesignPatternPlugin.STEER_MODES):
        out.add("steer_modes")
    if _round_bound(s) is not None:
        out.add("round_bound")
    if getattr(cls, "SENDS_TOOL_CALLS", True) is True:
        out.add("sends_tool_calls")
    if getattr(cls, PROTOCOL_ATTR, None):
        out.add("protocol")
    return out


def _outcome_problem(inst, trace) -> str:
    if broken := [e.message for e in trace.boundary_errors if e.code == "PLUGIN_ERROR"]:
        return f"the pattern raised: {broken}"
    kinds = set()
    if trace.client_responses:
        kinds.add("response")
    if trace.boundary_errors:
        kinds.add("error")
    if inst.kernel.q.ctrl != LifecycleState.RUNNING:
        kinds.add("not-running")
    elif trace.awaiting_hitl:
        kinds.add("hitl")
    if len(kinds) > 1:
        return f"more than one outcome {sorted(kinds)}"
    if not kinds and inst.kernel.q.dp != DpState.IDLE:
        return f"busy and silent, dp={inst.kernel.q.dp.value}"
    return ""


def _egress(trace) -> list[InvokeEngineIo]:
    return [sym for step in trace.steps for sym in step.egress if isinstance(sym, InvokeEngineIo)]


def _digest(s: Subject) -> dict:
    inst = instance(s)
    run = ops(inst.run_user_text("one")) + ops(inst.run_user_text("two", turn_id="u2"))
    return {"ops": run, "state": q_product_to_dict(inst.kernel.q)}


def _user_modules(cls: type):
    """The modules of the pattern's classes that are not the runtime's own."""
    seen = {}
    for base in cls.__mro__:
        mod = inspect.getmodule(base)
        if mod and not mod.__name__.startswith(("mas.runtime", "builtins", "abc", "typing")):
            seen[mod.__name__] = mod
    return list(seen.values())


# ---- the invariants ------------------------------------------------------------------------------------------------


@invariant("DP-01", "A pattern has a plugin id and a handle_event, and steer modes within after/preempt/replace.")
def _shape(s: Subject) -> None:
    p = s.make()
    assert isinstance(getattr(p, "plugin_id", None), str) and p.plugin_id, "plugin_id must be a non-empty string"
    assert callable(getattr(p, "handle_event", None)), "handle_event is missing"
    modes = getattr(p, "STEER_MODES", DesignPatternPlugin.STEER_MODES)
    assert set(modes) <= DesignPatternPlugin.STEER_MODES, f"STEER_MODES has unknown modes: {set(modes)}"


@invariant(
    "DP-02",
    "Every feed ends in exactly one outcome (answer, error or question), never a raise and never busy and silent.",
)
def _live(s: Subject) -> None:
    for name, inst, trace in _walk(s, (SCENARIOS,)):
        if problem := _outcome_problem(inst, trace):
            raise AssertionError(f"{name}: {problem}")


@invariant("DP-03", "A step leaves a dp state, and EGRESS_PENDING exactly when an egress is scheduled.")
def _legal_returns(s: Subject) -> None:
    bad: list[str] = []

    def make():
        p = s.make()
        real = p.handle_event

        def handle(q, run, event, **k):
            out = real(q, run, event, **k)
            if not isinstance(q.dp, DpState):
                bad.append(f"after {type(event).__name__} dp is {q.dp!r}")
            elif (q.dp == DpState.EGRESS_PENDING) != (q.scheduled_egress != "NONE"):
                bad.append(f"after {type(event).__name__} dp={q.dp.value} with scheduled egress {q.scheduled_egress!r}")
            return out

        p.handle_event = handle
        return p

    for scenario in SCENARIOS.values():
        for _ in scenario(replace(s, make=make)):
            pass
    assert bad == [], str(sorted(set(bad)))


@invariant(
    "DP-04",
    "A pattern is deterministic: two fresh instances fed the same inputs ask for the same calls and end alike.",
)
def _deterministic(s: Subject) -> None:
    assert _digest(s) == _digest(s)


@invariant(
    "DP-05",
    "A pattern keeps no state on the instance: what it holds when idle after a turn equals what it held before.",
)
def _stateless(s: Subject) -> None:
    inst = instance(s)
    before = copy.deepcopy(vars(inst.kernel.plugin))
    inst.run_user_text("one")
    inst.run_user_text("two", turn_id="u2")
    assert vars(inst.kernel.plugin) == before, "the instance kept per-turn state; keep it in q.dp_data"


@invariant("DP-06", "The product state, dp_data included, round-trips through JSON at every step of every scenario.")
def _checkpointable(s: Subject) -> None:
    for name, inst, _trace in _walk(s):
        q = inst.kernel.q
        try:
            wire = json.loads(json.dumps(q_product_to_dict(q)))
        except TypeError as exc:
            raise AssertionError(f"{name}: the state does not serialize: {exc}") from exc
        assert q_product_from_dict(wire) == q, f"{name}: the state does not survive a checkpoint"


@invariant(
    "DP-07",
    "A fresh pattern restored from a checkpoint taken at a hold finishes the turn as the uninterrupted one does.",
)
def _restorable(s: Subject) -> None:
    def start():
        return instance(s, egress_governance_plugin=HoldTools(), hitl_once_per_turn=True)

    def finish(inst, trace):
        answered = False
        for t in approve_all(inst, trace):
            answered = answered or bool(t.client_responses)
        return inst.kernel.q.dp, answered

    straight = start()
    first = straight.run_user_text("one")
    if not first.awaiting_hitl:
        return
    expected = finish(straight, first)
    interrupted = start()
    interrupted.run_user_text("one")
    snap = json.loads(json.dumps(interrupted.kernel.snapshot()))
    resumed = start()
    resumed.kernel.restore(snap)
    first = resumed.feed(
        HitlResolve(request_id=gov_first_hold_id(resumed.kernel.q), resolution=HitlResolveChoice.ALLOW)
    )
    assert finish(resumed, first) == expected, "the restored turn did not finish as the uninterrupted one"


@invariant(
    "DP-08",
    "A pattern reads no wall clock and no randomness (time only through an injected _clock, no uuid or random id).",
)
def _no_clock(s: Subject) -> None:
    module = type(s.make()).__module__
    parts = module.split(".")
    package = ".".join(parts[:3] if len(parts) > 3 else parts[:-1])  # its helpers: its own library
    hits: list[str] = []
    guarded = [
        (time, "time"),
        (time, "time_ns"),
        (time, "monotonic"),
        (time, "monotonic_ns"),
        (time, "perf_counter"),
        (uuid, "uuid4"),
        (uuid, "uuid1"),
        (os, "urandom"),
        (os, "getenv"),
        *[(random, n) for n in ("random", "randint", "choice", "shuffle", "uniform", "sample", "randrange")],
    ]
    originals = [(mod, attr, getattr(mod, attr)) for mod, attr in guarded]

    def guard(label, real):
        def inner(*a, **k):
            caller = sys._getframe(1).f_globals.get("__name__", "")
            if caller == module or caller == package or caller.startswith(package + "."):
                hits.append(label)
            return real(*a, **k)

        return inner

    try:
        for mod, attr, real in originals:
            setattr(mod, attr, guard(f"{mod.__name__}.{attr}", real))
        for scenario in (SCENARIOS["plain"], SCENARIOS["hold-approve"], HOSTILE["fuzz-1"]):
            for _ in scenario(s):
                pass
    finally:
        for mod, attr, real in originals:
            setattr(mod, attr, real)
    assert hits == [], f"the pattern read {sorted(set(hits))}"


def _kernel_writes(tree: ast.AST) -> set[str]:
    """Kernel-owned fields assigned on the product state or an alias of it, by ``x.f = v`` or ``setattr(x, "f", v)``."""
    alias = {"q", "ctx"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in alias:
            alias.update(t.id for t in node.targets if isinstance(t, ast.Name))
    written = set()
    for node in ast.walk(tree):
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, (ast.AugAssign, ast.AnnAssign))
            else []
        )
        for t in targets:
            for leaf in t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]:
                if (
                    isinstance(leaf, ast.Attribute)
                    and leaf.attr in KERNEL_FIELDS
                    and isinstance(leaf.value, ast.Name)
                    and leaf.value.id in alias
                ):
                    written.add(f"{leaf.attr} (line {leaf.lineno})")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "setattr"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id in alias
            and not (isinstance(node.args[1], ast.Constant) and node.args[1].value not in KERNEL_FIELDS)
        ):
            written.add(f"setattr (line {node.lineno})")
    return written


@invariant("DP-09", "A pattern never assigns a field the kernel owns (lifecycle, governance, human holds, waits).")
def _no_kernel_writes(s: Subject) -> None:
    # The kernel's own helpers write these fields while a pattern step runs, so a run cannot tell who wrote.
    written = set()
    for module in _user_modules(type(s.make())):
        written |= {f"{module.__name__}: {w}" for w in _kernel_writes(ast.parse(inspect.getsource(module)))}
    assert written == set(), f"the pattern assigns kernel-owned fields: {sorted(written)}"


@invariant("DP-10", "Every call the pattern asks for is judged by governance, and a blocked tool is never run.")
def _governed(s: Subject) -> None:
    spy = SpyEgress()
    inst = instance(s, egress_governance_plugin=GovernancePluginChain([HoldTools(), spy]), hitl_once_per_turn=True)
    calls = [
        sym.correlation_id
        for t in approve_all(inst, inst.run_user_text("one"), HitlResolveChoice.ALLOW)
        for sym in _egress(t)
    ]
    assert calls and set(calls) <= set(spy.seen), "a call reached the engine without the chain judging it"
    blocked = instance(s, egress_governance_plugin=HoldTools())
    for _ in approve_all(blocked, blocked.run_user_text("one"), HitlResolveChoice.BLOCK):
        pass
    assert blocked.driver.engine.tools_run == 0, "a tool the human blocked was run"


@invariant(
    "DP-11",
    "A turn starts clean: a user input or a steer from idle clears the turn scope, and turn two asks as turn one did.",
)
def _turns_are_independent(s: Subject) -> None:
    turn = [f for f in dc_fields(QProduct) if f.metadata.get("scope") == "turn"]
    for event in (
        UserInputReceived(user_turn_id="u1", text="hi"),
        OperatorSteerReceived(steer_id="s1", context_text="again"),
    ):
        inst = instance(s)
        for f in turn:
            setattr(inst.kernel.q, f.name, True if isinstance(_default(f), bool) else 3)
        inst.kernel.transition(event)
        leaked = {f.name: getattr(inst.kernel.q, f.name) for f in turn if getattr(inst.kernel.q, f.name) != _default(f)}
        assert leaked == {}, f"{type(event).__name__} left {leaked}"
    inst = instance(s)
    if getattr(
        inst.kernel.plugin, "RUN_SPANS_TURNS", False
    ):  # a protocol run lasts for several turns: turn two is not turn one
        return
    one = ops(inst.run_user_text("one"))
    inst.driver.engine.reset_turn_state()
    two = ops(inst.run_user_text("two", turn_id="u2"))
    assert one == two, f"turn two asked for {two}, turn one for {one}: state leaked between turns"


@invariant("DP-12", "A return nobody waits for (stale, duplicate or unknown id) is ignored: no egress and no change.")
def _stale_ids(s: Subject) -> None:
    inst = instance(s)
    inst.run_user_text("one")
    before = q_product_to_dict(inst.kernel.q)
    result = inst.kernel.transition(
        EngineIoReturn(correlation_id=987654, response_kind="MODEL_TEXT", next_step="STOP", text="late")
    )
    assert [e for e in result.egress if not isinstance(e, NoOp)] == [], "a return with an unknown id caused egress"
    assert q_product_to_dict(inst.kernel.q) == before, "a return with an unknown id changed the state"


@invariant("DP-13", "Inputs in any order never make the pattern raise or leave a state that cannot be checkpointed.")
def _fuzz(s: Subject) -> None:
    rng = random.Random(7)
    events = [
        lambda i: UserInputReceived(user_turn_id=f"f{i}", text="hi"),
        lambda i: CtxAssemblyComplete(collect_id=f"f{i}"),
        lambda i: OperatorSteerReceived(steer_id=f"s{i}", context_text="x"),
        lambda i: HitlResolve(request_id=rng.randint(1, 5), resolution=HitlResolveChoice.ALLOW),
        lambda i: EngineIoReturn(
            correlation_id=rng.randint(1, 6), response_kind="MODEL_TEXT", next_step="STOP", text="r"
        ),
        lambda i: EngineIoReturn(
            correlation_id=rng.randint(1, 6), response_kind="TOOL_RESULT", next_step="LLM_CALL", text="r"
        ),
    ]
    for round_no in range(8):
        inst = instance(s)
        for i in range(12):
            event = rng.choice(events)(i)
            result = inst.kernel.transition(event)
            broken = [e for e in result.egress if getattr(e, "code", "") == "PLUGIN_ERROR"]
            assert broken == [], f"round {round_no}: {type(event).__name__} made the pattern raise: {broken[0].message}"
            try:
                json.dumps(q_product_to_dict(inst.kernel.q))
            except TypeError as exc:
                raise AssertionError(f"round {round_no}: the state does not serialize: {exc}") from exc


UNKNOWN_PARAM_PROBE = {"__unknown_param__": 1, "strict_params": True}  # a param no pattern reads, asked to be refused


@invariant(
    "DP-14",
    "Params the pattern cannot run with are refused when it is configured.",
)
def _bad_params(s: Subject) -> None:
    for params in s.bad_params or [UNKNOWN_PARAM_PROBE]:
        spec = {**s.spec, "design_pattern": {"type": s.name, "params": params}}
        try:
            instance(replace(s, spec=spec)).run_user_text("one")
        except Exception:  # noqa: BLE001  (a refusal, raised or reported, is what is wanted)
            continue
        raise AssertionError(f"params {params!r} were accepted")


@invariant(
    "DP-15",
    "A pattern ends its turn however the model and the provider behave: no hang, no loop under the dispatch ceiling.",
)
def _terminates(s: Subject) -> None:
    def hung(*_):
        raise _Hung  # not an Exception: the kernel turns a pattern's exceptions into an error and goes on

    previous = signal.signal(signal.SIGALRM, hung)
    try:
        for name, scenario in HOSTILE.items():
            signal.alarm(WATCHDOG)
            for inst, _trace in scenario(s):
                assert not inst.driver.engine.exceeded, (
                    f"{name}: the turn went on after {inst.driver.engine.calls} engine calls, past the ceiling"
                )
            signal.alarm(0)
    except _Hung:
        raise AssertionError(f"no answer within {WATCHDOG}s: the pattern loops without calling the engine") from None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


@invariant(
    "DP-16",
    "A reply that is empty, huge, malformed or out of phase never makes the pattern raise or end without an outcome.",
)
def _hostile_replies(s: Subject) -> None:
    for name, inst, trace in _walk(s, (HOSTILE,)):
        if broken := [e.message for e in trace.boundary_errors if e.code == "PLUGIN_ERROR"]:
            raise AssertionError(f"{name}: the pattern raised: {broken}")
        if not trace.client_responses and not trace.boundary_errors and not trace.awaiting_hitl:
            assert inst.kernel.q.dp == DpState.IDLE, f"{name}: busy and silent, dp={inst.kernel.q.dp.value}"


def _run_all(s: Subject, name: str):
    """One scenario to its end: the ops it asked for, and the state it ended in."""
    asked: list[str] = []
    last = None
    for last, trace in SCENARIOS[name](s):  # noqa: B007
        asked += ops(trace)
    return asked, q_product_to_dict(last.kernel.q)


@invariant(
    "DP-17",
    "A fresh pattern restored from a checkpoint taken after any step carries on exactly as the uninterrupted run does.",
)
def _restorable_at_every_step(s: Subject) -> None:
    for name in ("plain", "hold-approve", "batch-retry"):
        expected = _run_all(s, name)
        count = len(_steps_of(s, name))
        for k in range(1, count):

            def swap(inst, n, k=k):
                if n == k:
                    snap = json.loads(json.dumps(inst.kernel.snapshot()))
                    inst.kernel.plugin = fresh_plugin(s, like=inst.kernel.plugin)
                    inst.kernel.restore(snap)

            got = _run_all(replace(s, on_step=swap), name)
            assert got == expected, f"{name}: a restore after step {k} changed the run"


def _steps_of(s: Subject, name: str) -> list:
    last = None
    for last, _ in SCENARIOS[name](s):  # noqa: B007
        pass
    return last.steps


@invariant(
    "DP-18",
    "A return that was already applied, or belongs to an earlier turn, is ignored: no egress and no change.",
)
def _duplicate_returns(s: Subject) -> None:
    def replayed(inst, where):
        returns = [st.event for st in inst.steps if isinstance(st.event, EngineIoReturn) and st.matched]
        if not returns:
            return
        for event in returns:
            before = q_product_to_dict(inst.kernel.q)
            result = inst.kernel.transition(event)
            assert [e for e in result.egress if not isinstance(e, NoOp)] == [], (
                f"{where}: a replayed return caused egress"
            )
            assert q_product_to_dict(inst.kernel.q) == before, f"{where}: a replayed return changed the state"

    inst = instance(s, egress_governance_plugin=HoldTools(), hitl_once_per_turn=True)
    trace = inst.run_user_text("one")
    if trace.awaiting_hitl:
        replayed(inst, "at a hold")
        for _ in approve_all(inst, trace):
            pass
    replayed(inst, "after the turn")


@invariant("DP-19", "A pattern keeps no state in module or class variables, which no checkpoint holds.")
def _no_shared_state(s: Subject) -> None:
    def shared(cls):
        found = {}
        for module in _user_modules(cls):
            for name, value in vars(module).items():
                if isinstance(value, (list, dict, set)) and not name.startswith("__"):
                    found[f"{module.__name__}.{name}"] = copy.deepcopy(value)
        for base in cls.__mro__:
            if not base.__module__.startswith(("mas.runtime", "builtins", "abc")):
                for name, value in vars(base).items():
                    if isinstance(value, (list, dict, set)) and not name.startswith("__"):
                        found[f"{base.__qualname__}.{name}"] = copy.deepcopy(value)
        return found

    cls = type(s.make())
    before = shared(cls)
    for scenario in (SCENARIOS["plain"], SCENARIOS["hold-approve"], HOSTILE["fuzz-1"]):
        for _ in scenario(s):
            pass
    changed = sorted(k for k, v in shared(cls).items() if before.get(k) != v)
    assert changed == [], f"the run changed shared variables: {changed}"


@invariant(
    "DP-20", "A pattern is deterministic across processes: set and dict order from the hash seed changes nothing."
)
def _hash_seed(s: Subject) -> None:
    cls = type(s.make())
    target = s.target or f"{cls.__module__}:{cls.__qualname__}"
    digests = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "mas.testkit.validate",
                "digest",
                target,
                "--spec",
                json.dumps(s.spec),
                *(["--reply", s.reply] if s.reply is not None else []),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert done.returncode == 0, f"the child process failed: {done.stderr[-300:]}"
        digests.append(done.stdout.strip().splitlines()[-1])
    assert digests[0] == digests[1], "two runs with different hash seeds ended differently"


@invariant(
    "DP-21", "Every call the pattern asks for is one the kernel registered a wait for (egress only through helpers)."
)
def _calls_are_registered(s: Subject) -> None:
    for name, inst, _trace in _walk(s):
        for st in inst.steps:
            for sym in st.egress:
                if isinstance(sym, InvokeEngineIo) and sym.correlation_id not in st.waits:
                    raise AssertionError(f"{name}: {sym.op} #{sym.correlation_id} has no wait in the kernel's table")
        inst.steps.clear()


@invariant(
    "DP-22",
    "Every step is one the scheduler of the pattern allows, and rests only in IDLE, CTX_BUILD or AWAITING_INGRESS.",
)
def _scheduler_steps(s: Subject) -> None:
    seen = {}
    for name, inst, _trace in _walk(s):
        seen[id(inst)] = (name, inst)
    for name, inst in seen.values():
        for st in inst.steps:
            if problem := dp_model.step_problem(st):
                raise AssertionError(f"{name}: {problem}")


@invariant(
    "DP-23", "After a model reply the pattern asks for what its reference schedule says (react, single_pass, cot)."
)
def _follows_model(s: Subject) -> None:
    model = _model(s)
    seen = {}
    for name, inst, _trace in _walk(s):
        seen[id(inst)] = (name, inst)
    for name, inst in seen.values():
        for st in inst.steps:
            if problem := dp_model.schedule_problem(model, st, inst.kernel.config):
                raise AssertionError(f"{name}: {problem}")


@invariant("DP-24", "Params of the wrong type or shape never make a turn raise: they are refused or ignored.")
def _junk_params(s: Subject) -> None:
    for params in (42, [1], "x", {"__junk__": None}):
        spec = {**s.spec, "design_pattern": {"type": s.name, "params": params}}
        try:
            inst = instance(replace(s, spec=spec))
            trace = inst.run_user_text("one")
        except Exception:  # noqa: BLE001  (refused when it is configured)
            continue
        broken = [e.message for e in trace.boundary_errors if e.code == "PLUGIN_ERROR"]
        assert broken == [], f"params {params!r} made the turn raise: {broken}"


# ---- timers: a pattern arms them with the timer_set and timer_cancel tools ------------------------------------------

_MAX_TIMER_ID = 256
_ME = "a"  # the agent of the kit's kernel: a timer message is sent by the agent to itself


def _arms_timers(s: Subject) -> bool:
    """What the pattern declares: it arms timers (``ARMS_TIMERS = True``), or it does not (the default)."""
    return bool(getattr(s.make(), "ARMS_TIMERS", False))


def _timer_asks(inst) -> list[tuple[str, dict]]:
    return [st.tool for st in inst.steps if st.tool is not None and st.tool[0] in ("timer_set", "timer_cancel")]


@invariant(
    "DP-25",
    "A timer a pattern arms has an id and a finite delay of zero or more: timer_set(id, after_s), timer_cancel(id).",
)
def _timer_calls(s: Subject) -> None:
    seen = False
    for name, inst, _trace in _walk(s):
        for tool, args in _timer_asks(inst):
            seen = True
            ident = args.get("id")
            assert isinstance(ident, str) and 0 < len(ident) <= _MAX_TIMER_ID, f"{name}: {tool} with the id {ident!r}"
            if tool == "timer_set":
                after = args.get("after_s")
                assert isinstance(after, (int, float)) and not isinstance(after, bool) and 0 <= after < float("inf"), (
                    f"{name}: timer_set after {after!r} seconds"
                )
            assert set(args) <= {"id", "after_s"}, f"{name}: {tool} with arguments {sorted(args)}"
    if not _arms_timers(s):
        assert not seen, "the pattern declares it arms no timer (ARMS_TIMERS = False) and asked for one"
        return
    assert seen, "the pattern declares it arms timers (ARMS_TIMERS = True) and armed none"


@invariant(
    "DP-26",
    "A timer message (agent to itself, its id as text), alone or beside a peer's, in either order, is handled.",
)
def _timer_messages(s: Subject) -> None:
    first = instance(s)
    first.run_user_text("one")
    armed = [args["id"] for tool, args in _timer_asks(first) if tool == "timer_set" and isinstance(args.get("id"), str)]
    assert armed, "the pattern declares it arms timers (ARMS_TIMERS = True) and armed none"
    due = armed[0]
    for order in ((due, "two"), ("two", due), (due, due), ("no-such-timer",)):
        inst = instance(s)
        inst.run_user_text("one")
        for n, text in enumerate(order):
            inst.driver.engine.reset_turn_state()
            trace = inst.run_user_text(text, turn_id=f"t{n}", sender=_ME if text in (due, "no-such-timer") else "")
            assert not (problem := _outcome_problem(inst, trace)), f"{list(order)}: {problem}"
            wire = json.loads(json.dumps(q_product_to_dict(inst.kernel.q)))
            assert q_product_from_dict(wire) == inst.kernel.q, f"{list(order)}: the state does not survive a checkpoint"


# ---- pause, steer, timers across an ended turn, round bound, own calls ---------------------------------------------

PAUSE_S = 3600.0  # how long the clock runs while a pattern is paused


def _asked(trace) -> list[str]:
    """What a feed asked the world for: engine calls and context assemblies."""
    return ops(trace) + [
        type(sym).__name__ for step in trace.steps for sym in step.egress if isinstance(sym, RequestCtxAssembly)
    ]


def _said(trace) -> list[str]:
    return [str(getattr(r, "content", r)) for r in trace.client_responses]


def _pause_quietly(inst, s: Subject, where: str) -> None:
    """Pause, let time pass and feed every kind of input: nothing may be asked and nothing may change."""
    inst.pause()
    q = inst.kernel.q
    before = (q.dp, copy.deepcopy(q.dp_data))
    s.now[0] += PAUSE_S
    for event in (
        UserInputReceived(user_turn_id="p1", text="while paused"),
        OperatorSteerReceived(steer_id="p2", context_text="while paused"),
        CtxAssemblyComplete(collect_id="p3"),
        EngineIoReturn(correlation_id=424242, response_kind="MODEL_TEXT", next_step="STOP", text="late"),
    ):
        trace = inst.feed(event)
        assert _asked(trace) == [] and not trace.client_responses, (
            f"{where}: paused, the pattern asked for {_asked(trace)} on {type(event).__name__}"
        )
    q = inst.kernel.q
    assert (q.dp, q.dp_data) == before, f"{where}: the pattern's state changed while it was paused"


def _end_state(inst) -> str:
    return inst.kernel.q.dp.value  # not dp_data: a pattern may stamp the time it started, and the clock moved


@invariant(
    "DP-27",
    "A pause then a resume, however long, continues as the uninterrupted run; paused, the pattern asks for nothing.",
)
def _pause_resume(s: Subject) -> None:
    start_clock = s.now[0]

    def at_a_hold(pause: bool):
        inst = instance(s, egress_governance_plugin=HoldTools(), hitl_once_per_turn=True)
        trace = inst.run_user_text("one")
        asked, said = ops(trace), _said(trace)
        if pause and trace.awaiting_hitl:
            _pause_quietly(inst, s, "at a hold")
            inst.resume()
        while trace.awaiting_hitl:
            trace = inst.feed(
                HitlResolve(request_id=gov_first_hold_id(inst.kernel.q), resolution=HitlResolveChoice.ALLOW)
            )
            asked, said = asked + ops(trace), said + _said(trace)
        return asked, said, _end_state(inst)

    def between_turns(pause: bool):
        inst = instance(s)
        asked = ops(inst.run_user_text("one"))
        if pause:
            _pause_quietly(inst, s, "between turns")
            inst.resume()
        inst.driver.engine.reset_turn_state()
        trace = inst.run_user_text("two", turn_id="u2")
        return asked + ops(trace), _said(trace), _end_state(inst)

    try:
        for where, run in (("at a hold", at_a_hold), ("between turns", between_turns)):
            s.now[0] = start_clock
            expected = run(False)
            s.now[0] = start_clock
            assert run(True) == expected, f"{where}: after a pause and a resume the run is not the uninterrupted one"
    finally:
        s.now[0] = start_clock


def _steered(s: Subject, mode: str):
    eng = Engine(steer=mode)
    inst = instance(s, engine=eng)
    try:
        trace = inst.run_user_text("one", session_id=STEER_SESSION)
    finally:
        clear_steer()
    return eng, inst, trace


@invariant(
    "DP-28",
    "A steer does what its mode says: after starts a clean turn, preempt restarts the open turn, replace drops it.",
)
def _steer_modes(s: Subject) -> None:
    declared = getattr(s.make(), "STEER_MODES", DesignPatternPlugin.STEER_MODES)
    spans = bool(getattr(s.make(), "RUN_SPANS_TURNS", False))
    plain = instance(s)
    base = ops(plain.run_user_text("one"))
    first_model = next((i for i, op in enumerate(base) if op == "LLM_CALL"), None)
    checked = 0
    if "after" in declared:
        inst = instance(s)
        inst.run_user_text("one")
        inst.driver.engine.reset_turn_state()
        trace = inst.feed(OperatorSteerReceived(steer_id="s1", context_text="after"))
        assert not (problem := _outcome_problem(inst, trace)), f"after: {problem}"
        assert len(trace.client_responses) == 1, f"after: a steer from idle got {len(trace.client_responses)} answers"
        assert spans or ops(trace) == base, f"after: a steer from idle asked {ops(trace)}, a new task asks {base}"
        checked += 1
    for mode in ("preempt", "replace"):
        if mode not in declared or first_model is None:
            continue
        eng, inst, trace = _steered(s, mode)
        if not eng.steered:
            continue
        asked = ops(trace)
        assert not (problem := _outcome_problem(inst, trace)), f"{mode}: {problem}"
        broken = [e.message for e in trace.boundary_errors if e.code == "PLUGIN_ERROR"]
        assert broken == [], f"{mode}: the pattern raised: {broken}"
        assert len(trace.client_responses) == 1, (
            f"{mode}: a steered turn ended with {len(trace.client_responses)} answers, not one"
        )
        assert mode == "preempt" or PARTIAL.strip() not in "".join(_said(trace)), (
            f"{mode}: the dropped words were answered"
        )
        assert spans or asked == base[: first_model + 1] + base, (
            f"{mode}: the steered turn asked {asked}, not the cancelled call then a new turn "
            f"({base[: first_model + 1] + base})"
        )
        checked += 1
    assert checked, (
        f"it declares the steer modes {sorted(declared)} and none could be tried: a steer from idle needs 'after', "
        "and a steer of a running call needs a model call"
    )


def _ended_turn_runs(s: Subject, fail_at: int = 0):
    """Turn one, in which the model's call number ``fail_at`` fails (none when 0): the kernel ends the turn."""
    eng = Engine(fail_at=fail_at)
    inst = instance(s, engine=eng, gov_ingress_profile=GovIngressProfile.BLOCK_ON_ERROR)
    inst.run_user_text("one")
    return inst, eng


@invariant(
    "DP-29",
    "A timer the pattern armed is still its own after a turn the kernel ended: its message gets the same answer.",
)
def _timer_kept(s: Subject) -> None:
    whole, whole_engine = _ended_turn_runs(s)
    armed = [args["id"] for tool, args in _timer_asks(whole) if tool == "timer_set" and isinstance(args.get("id"), str)]
    assert armed, "the pattern declares it arms timers (ARMS_TIMERS = True) and armed none"
    assert whole_engine.llm_calls, (
        "the pattern declares it arms timers (ARMS_TIMERS = True) and calls no model: the kit ends a turn by "
        "failing one of its model calls"
    )
    ended, eng = _ended_turn_runs(s, min(2, whole_engine.llm_calls))
    assert eng.failed, "the model call that was to fail was never made in the second run of the turn"
    seen = []
    for inst in (whole, ended):
        asks = _timer_asks(inst)
        inst.driver.engine.reset_turn_state()
        trace = inst.run_user_text(armed[0], turn_id="t2", sender=_ME)
        seen.append((ops(trace), _said(trace), [e.code for e in trace.boundary_errors], asks, _timer_asks(inst)))
    cancels = [{a["id"] for t, a in (asks + after) if t == "timer_cancel"} for *_, asks, after in seen]
    assert cancels[1] <= cancels[0], (
        f"the pattern cancelled {sorted(cancels[1] - cancels[0])} when the kernel ended its turn"
    )
    assert seen[0][:3] == seen[1][:3], (
        f"the timer message {armed[0]!r} got {seen[1][:3]} after an ended turn, {seen[0][:3]} after a finished one"
    )


@invariant(
    "DP-30",
    "A pattern with a round bound stops at it when the model always asks for another round (when max_rounds is given).",
)
def _rounds_bounded(s: Subject) -> None:
    bound = _round_bound(s)
    eng = Engine(mode="always_tool")
    inst = instance(s, engine=eng, max_auto_steps=10_000)
    trace = inst.run_user_text("one")
    assert not eng.exceeded, f"the pattern was still asking after {eng.calls} calls: no bound of its own"
    assert not [e for e in trace.boundary_errors if e.code == "STEP_BUDGET_EXHAUSTED"], "the dispatch ceiling ended it"
    assert not (problem := _outcome_problem(inst, trace)), problem
    assert eng.llm_calls <= bound, f"{eng.llm_calls} model calls in one turn, its bound is {bound}"


def _own(name: str, module: str, package: str) -> bool:
    return name == module or name == package or name.startswith(package + ".")


@invariant(
    "DP-31",
    "The pattern mints no correlation id and calls no engine itself: ids come from the kernel, calls go out as egress.",
)
def _no_own_calls(s: Subject) -> None:
    module = type(s.make()).__module__
    parts = module.split(".")
    package = ".".join(parts[:3] if len(parts) > 3 else parts[:-1])
    allocated: set[int] = set()
    hits: list[str] = []
    real_alloc = RunLedger.allocate_correlation_id

    def alloc(self, *a, **k):
        cid = real_alloc(self, *a, **k)
        allocated.add(cid)
        return cid

    def spy(real):
        def inner(self, io, *a, **k):
            frame = sys._getframe(1)
            while frame is not None:
                name = frame.f_globals.get("__name__", "")
                if name.startswith("mas.runtime.driver"):
                    break  # the kernel's own call
                if _own(name, module, package):
                    hits.append(f"{name}.{frame.f_code.co_name}")
                    break
                frame = frame.f_back
            return real(self, io, *a, **k)

        return inner

    classes = [SimulatedEngine, Engine]
    originals = [(c, c.__dict__["ainvoke"]) for c in classes]
    asked: set[int] = set()
    try:
        RunLedger.allocate_correlation_id = alloc
        for c, real in originals:
            c.ainvoke = spy(real)
        for _name, inst, _trace in _walk(s):
            for st in inst.steps:
                asked |= {sym.correlation_id for sym in st.egress if isinstance(sym, InvokeEngineIo)}
            inst.steps.clear()
    finally:
        RunLedger.allocate_correlation_id = real_alloc
        for c, real in originals:
            c.ainvoke = real
    assert hits == [], f"the pattern called an engine itself, from {sorted(set(hits))}"
    assert asked <= allocated, (
        f"the pattern asked for calls with ids the kernel never allocated: {sorted(asked - allocated)}"
    )


# ---- the lifecycle and the human's answers: what the kernel keeps for every pattern ---------------------------------


def _gaps(inst) -> tuple[list[str], list[str]]:
    """From the ledger: the tool calls a model would be shown with no result row, and the calls with two result rows."""
    store = WorkingMemoryStore()
    store.project_new(sorted(inst.kernel.run.events, key=lambda r: r.seq))
    asked = [c["id"] for m in store.messages if m.get("tool_calls") for c in m["tool_calls"]]
    answered = [str(m.get("tool_call_id")) for m in store.messages if m.get("role") == "tool"]
    rows = [r.correlation_id for r in inst.kernel.run.events if r.response_kind in ("TOOL_RESULT", "ERROR")]
    twice = {a for a in answered if answered.count(a) > 1} | {f"call of id {c}" for c in rows if rows.count(c) > 1}
    return [c for c in asked if c not in answered], sorted(twice)


def _lifecycle_in_flight(s: Subject, events, engine: Engine):
    """A turn in which the lifecycle events land right after the step that sends the first tool call.

    Returns ``(instance, landed)``; ``landed`` is False when the pattern sent no tool call.
    """
    inst = instance(s, engine=engine, parallel_tool_calls=True)
    real = inst.kernel.transition
    landed = []

    def transition(event):
        result = real(event)
        if not landed and any(isinstance(e, InvokeEngineIo) and e.op == "TOOL_CALL" for e in result.egress):
            landed.append(True)
            for make in events:
                real(make())
        return result

    inst.kernel.transition = transition
    try:
        inst.run_user_text("one")
    finally:
        inst.kernel.transition = real
    return inst, bool(landed)


@invariant(
    "DP-33",
    "After an abort, and after a pause for the calls it interrupts, every tool call on the ledger has a result row, "
    "and none has two: a second abort, or a pause then an abort, answers nothing twice.",
)
def _calls_answered(s: Subject) -> None:
    """In flight (one call and a batch) and held for a human. A pause keeps a held call open: it is still waiting."""
    checked = 0
    bad: list[str] = []

    def look(label: str, inst, *, open_ok: bool = False) -> None:
        nonlocal checked
        checked += 1
        open_calls, twice = _gaps(inst)
        if open_calls and not open_ok:
            bad.append(f"{label}: the tool calls {open_calls} have no result row")
        if twice:
            bad.append(f"{label}: the tool calls {twice} were answered twice")

    cases = (
        ("an abort", [LifecycleAbort], False),
        ("a pause", [LifecyclePause], False),
        ("a pause then an abort", [LifecyclePause, LifecycleAbort], False),
        ("two aborts", [LifecycleAbort, LifecycleAbort], False),
    )
    for label, events, _ in cases:
        for kind in (Engine, BatchEngine):
            inst, landed = _lifecycle_in_flight(s, events, kind())
            if landed:
                look(f"{label} while {'a batch' if kind is BatchEngine else 'a call'} runs", inst)
    for label, steps in (
        ("an abort", (LifecycleAbort,)),
        ("a pause then an abort", (LifecyclePause, LifecycleAbort)),
        ("two aborts", (LifecycleAbort, LifecycleAbort)),
        ("a pause", (LifecyclePause,)),
    ):
        inst = instance(s, egress_governance_plugin=HoldTools(), hitl_once_per_turn=True)
        if not inst.run_user_text("one").awaiting_hitl:
            continue
        for make in steps:
            inst.feed(make())
        look(f"{label} while a call is held for a human", inst, open_ok=steps == (LifecyclePause,))
    assert checked, "it declares it sends tool calls (SENDS_TOOL_CALLS = True) and sent none, in flight or held"
    assert not bad, "; ".join(dict.fromkeys(bad))


def _held(s: Subject, **cfg):
    """A kernel stopped at a tool call held for a human: ``(instance, engine, request id)`` or None."""
    eng = Engine()
    inst = instance(s, engine=eng, egress_governance_plugin=HoldTools(), hitl_once_per_turn=True, **cfg)
    if not inst.run_user_text("one").awaiting_hitl:
        return None
    return inst, eng, gov_first_hold_id(inst.kernel.q)


def _kernel_state(inst) -> tuple:
    return json.dumps(q_product_to_dict(inst.kernel.q), sort_keys=True, default=str), len(inst.kernel.run.events)


def _outcome(inst, eng, trace) -> tuple:
    """What a feed led to, for comparing two runs: the tools run so far, what was asked and said, and where it rests."""
    return eng.tools_run, tuple(ops(trace)), tuple(_said(trace)), trace.awaiting_hitl, inst.kernel.q.dp.value


def _stray_answers(s: Subject, *, paused: bool, stray: bool):
    """The held call answered once, with or without answers for requests nobody asked about before it."""
    found = _held(s)
    if found is None:
        return None
    inst, eng, rid = found
    where = "paused" if paused else "running"
    if paused:
        inst.pause()
    if stray:
        for other in (rid + 100, 10**6):
            before = _kernel_state(inst)
            trace = inst.feed(HitlResolve(request_id=other, resolution=HitlResolveChoice.ALLOW))
            assert _kernel_state(inst) == before, f"{where}, an answer for request {other} changed the state"
            assert not ops(trace) and not trace.client_responses, (
                f"{where}, an answer for request {other} made the kernel act"
            )
    if paused:
        inst.resume()
    done = inst.feed(HitlResolve(request_id=rid, resolution=HitlResolveChoice.ALLOW))
    if stray:
        before = _kernel_state(inst)  # answered now: its id is one nobody waits for either
        inst.feed(HitlResolve(request_id=rid, resolution=HitlResolveChoice.BLOCK))
        assert _kernel_state(inst) == before, f"{where}, a second answer for an answered request changed the state"
    return _outcome(inst, eng, done)


@invariant(
    "DP-34",
    "A human's answer for a request nobody asked about (an invented id, one already answered) changes no state, "
    "running or paused, and the request that is open is still answered as if it had not come.",
)
def _unknown_answer(s: Subject) -> None:
    checked = 0
    for paused in (False, True):
        plain = _stray_answers(s, paused=paused, stray=False)
        if plain is None:
            continue
        with_strays = _stray_answers(s, paused=paused, stray=True)
        where = "paused" if paused else "running"
        assert with_strays == plain, (
            f"{where}, answers for unknown requests before the real one led to {with_strays}, not to {plain}"
        )
        checked += 1
    assert checked, "it declares it sends tool calls (SENDS_TOOL_CALLS = True) and none was held for a human"


_STRICT = {HitlResolveChoice.ALLOW: 0, HitlResolveChoice.SKIP: 1, HitlResolveChoice.BLOCK: 2}


def _paused_answers(s: Subject, answers):
    """The held call answered while paused by each of ``answers`` in turn (operator ids ``0``, ``1``...), then resumed.

    Returns ``(the answer the kernel kept, what the resume led to)``, or None when no call is held.
    """
    found = _held(s)
    if found is None:
        return None
    inst, eng, rid = found
    inst.pause()
    for number, choice in enumerate(answers):
        inst.feed(HitlResolve(request_id=rid, resolution=choice, operator_context={"operator_id": str(number)}))
    kept = dict(inst.kernel.q.hitl_holds[rid].deferred)
    return (kept.get("resolution"), (kept.get("operator_context") or {}).get("operator_id")), _outcome(
        inst, eng, inst.resume()
    )


@invariant(
    "DP-35",
    "While paused, a later stricter answer to a held call wins (block over skip over approval), and an answer that is "
    "equal or milder never replaces the first.",
)
def _stricter_answer_wins(s: Subject) -> None:
    checked = 0
    bad: list[str] = []
    for first, second in itertools.product(_STRICT, repeat=2):
        both = _paused_answers(s, [first, second])
        if both is None:
            continue
        winner = 1 if _STRICT[second] > _STRICT[first] else 0
        kept, outcome = both
        alone = _paused_answers(s, [(first, second)[winner]])
        label = f"{first.value} then {second.value} while paused"
        if kept[1] != str(winner):
            bad.append(f"{label}: the kernel keeps the {('first', 'second')[kept[1] == '1']} answer, {kept[0]}")
        elif outcome != alone[1]:
            bad.append(
                f"{label}: after the resume the run is {outcome}, not the run of {(first, second)[winner].value} alone"
            )
        checked += 1
    assert checked, "it declares it sends tool calls (SENDS_TOOL_CALLS = True) and none was held for a human"
    assert not bad, "; ".join(bad[:3]) + (f" (and {len(bad) - 3} more)" if len(bad) > 3 else "")


# ---- a pattern that plays a role in a protocol --------------------------------------------------------------------

PROTOCOL_ATTR = "protocol_conformance"
"""What a pattern that runs a multi-party protocol declares for DP-32, as a class attribute of this shape::

    protocol_conformance = {
        "spec": {...},                     # the agent spec to run under (the pattern's params, the peers)
        "reply": lambda agent, task: str,  # what every party answers when all of them keep to the protocol
        "phases": {"decide": lambda agent, task: bool},  # which phase a request to a party belongs to
        "bad": {"decide": ["", "not json"]},  # replies out of schema or out of phase, by phase
        "applied": lambda answer: bool,    # whether the turn's answer shows a party's message was applied
    }
"""


class ProtocolEngine(Engine):
    """Answers each delegation with ``reply(agent, task)``, and records the calls in order."""

    def __init__(self, reply) -> None:
        super().__init__()
        self.say = reply
        self.instance = None
        self.log: list[tuple[str, str]] = []

    async def ainvoke(self, io):
        q = self.instance.kernel.q
        name, args = q.pending_tool_name, dict(q.pending_tool_args or {})
        agent = str(name).removeprefix("delegate_to_")
        task = str(args.get("task") or "")
        self.log.append((agent, task))
        text = self.say(agent, task) if str(name).startswith("delegate_to_") else "recorded"
        return EngineIoReturn(
            correlation_id=io.correlation_id, response_kind="TOOL_RESULT", next_step="STOP", text=text
        )


def _protocol_turn(s: Subject, decl: dict, reply) -> tuple[bool, str, list[tuple[str, str]]]:
    """One turn under the declared spec with the given replies: ``(applied, answer, calls)``."""
    subject = replace(s, spec=decl["spec"])
    engine = ProtocolEngine(reply)
    inst = instance(subject, engine=engine, max_auto_steps=CEILING)
    engine.instance = inst
    trace = inst.run_user_text("task")
    if broken := [e.message for e in trace.boundary_errors if e.code == "PLUGIN_ERROR"]:
        raise AssertionError(f"the pattern raised: {broken}")
    assert trace.client_responses, "the turn ended with no answer"
    answer = str(trace.client_responses[-1].content)
    return bool(decl["applied"](answer)), answer, engine.log


@invariant(
    "DP-32",
    "A pattern that plays a role in a protocol rejects a message out of schema or out of phase and never applies it.",
)
def _protocol_role(s: Subject) -> None:
    decl = getattr(type(s.make()), PROTOCOL_ATTR)
    good = decl["reply"]
    applied, answer, calls = _protocol_turn(s, decl, good)
    assert applied, (
        f"a run where every party keeps to the protocol applies nothing, so the check proves nothing: {answer[:200]}"
    )
    phases = decl["phases"]
    seen = {name for name in phases if any(phases[name](a, t) for a, t in calls)}
    assert seen == set(phases), f"the good run never reached the phase(s) {sorted(set(phases) - seen)}"
    for phase, replies in decl["bad"].items():
        assert phase in phases, f"the declaration has bad replies for an unknown phase {phase!r}"
        for bad in replies:

            def reply(agent: str, task: str, phase=phase, bad=bad) -> str:
                return bad if phases[phase](agent, task) else good(agent, task)

            applied, answer, _ = _protocol_turn(s, decl, reply)
            assert not applied, f"a reply in phase {phase} out of schema or out of phase was applied: {bad[:60]!r}"


@invariant(
    "DP-36",
    "The pattern asks the host only for what it declared (USES): a model call, a tool call or a steer it did not "
    "declare is refused with a typed error and one api_refused event, the step is undone, and no state moves.",
)
def _asks_only_what_it_declared(s: Subject) -> None:
    from mas.runtime.boundary import apis
    from mas.runtime.boundary.pattern_gate import DOORS, PatternGate, pattern_declared
    from mas.testkit.contracts.base import probe_undeclared

    cls = type(s.make())
    inst = instance(s)
    trace = inst.run_user_text("one")
    inst.driver.engine.reset_turn_state()
    trace2 = inst.feed(OperatorSteerReceived(steer_id="s1", context_text="again"))
    for t in (trace, trace2):
        refused = [e.message for e in t.boundary_errors if e.code == "API_NOT_DECLARED"]
        assert not refused, f"the pattern asked for something it did not declare: {refused}"
    bare = instance(s)  # the same pattern, with its declaration taken away: the kernel must refuse what it asks
    bare.kernel.plugin.__class__ = type(
        cls.__name__, (cls,), {"USES": frozenset(), "SENDS_TOOL_CALLS": False, "ARMS_TIMERS": False}
    )
    refused_run = bare.run_user_text("one")
    assert [e for e in refused_run.boundary_errors if e.code == "API_NOT_DECLARED"], (
        "the kernel took a model call from a pattern that declares nothing"
    )
    assert not _egress(refused_run), "a model call or a tool call the pattern did not declare reached the engine"
    assert bare.kernel.q.dp == DpState.IDLE, "a refused step left the turn open"
    steerless = instance(s)  # asks the model and tools as it declared, but takes no steer: a steer is refused
    steerless.kernel.plugin.__class__ = type(
        cls.__name__, (cls,), {"USES": frozenset({"model.call", "tools.call"}), "ARMS_TIMERS": False}
    )
    refused_steer = steerless.feed(OperatorSteerReceived(steer_id="s0", context_text="x"))
    assert [e for e in refused_steer.boundary_errors if e.code == "API_NOT_DECLARED"], (
        "the kernel took a steer from a pattern that declares none"
    )
    assert steerless.kernel.q.dp == DpState.IDLE and not _egress(refused_steer), "a refused steer moved the state"
    gate = PatternGate(inst.kernel.plugin)
    assert gate.api.refused == 0, "a pattern's own run was refused by its own declaration"
    doors = {
        name: DOORS.get(name, lambda *_a, **_k: None)
        for name, spec in apis.ALL.items()
        if "design_pattern" in spec.kinds
    }
    for declared_set in (pattern_declared(cls), frozenset()):
        bad = probe_undeclared(
            "design_pattern",
            cls.__name__,
            declared_set,
            doors,
            probe=lambda: (inst.kernel.q.dp, inst.kernel.q.ctrl, len(inst.kernel.run.events)),
        )
        assert not bad, "; ".join(bad)


# ---- running the checks --------------------------------------------------------------------------------------------


def run_invariants(subject: Subject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    """Run each invariant on its own: ``(id, statement, verdict, detail)``, verdict ok, skip, fail or error."""
    return run_all(INVARIANTS, subject, only, Applies("design_pattern", declared(subject)))


def export_traces(subject: Subject) -> list[dict]:
    """Every scenario's run as JSON (see :func:`mas.testkit.contracts.dp_model.export`)."""
    runs = []
    for group in (SCENARIOS, HOSTILE):
        for name, scenario in group.items():
            last = None
            for last, _ in scenario(subject):  # noqa: B007
                pass
            runs.append(dp_model.export(name, subject.name, _model(subject), last.kernel.config, last.steps))
    return runs


class DesignPatternConformance:
    """Pytest mixin: subclass it, set ``pattern_class``, and every invariant runs as a test."""

    pattern_class: type | None = None
    pattern_name: str | None = None
    bad_params: list[dict] | None = None
    max_rounds: int | None = None  # the most model calls one turn may make, when the pattern declares a round bound
    first_reply: str | None = None  # what the model says with its first tool call of a turn, for a pattern that plans
    trace_model: str | None = None
    target: str | None = None
    model_reply: str | None = (
        None  # what the simulated model answers when it is done, for a pattern that reads structure
    )

    def make_pattern(self):
        assert self.pattern_class is not None, "set pattern_class or override make_pattern"
        return self.pattern_class()

    def spec(self) -> dict:
        return {"communication": {"peers": ["b", "c"]}}

    def _subject(self) -> Subject:
        p = self.make_pattern()
        cls = type(p)
        target = self.target or f"{cls.__module__}:{cls.__qualname__}"
        return Subject(
            self.make_pattern,
            self.pattern_name or p.plugin_id,
            self.spec(),
            self.bad_params,
            target=target,
            model=self.trace_model,
            reply=self.model_reply,
            max_rounds=self.max_rounds,
            first_reply=self.first_reply,
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("design_pattern", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc


# ---- the registered patterns: the roster and params each one needs to run -------------------------------------------

SIMPLE_TABLE = {
    "start": "a",
    "states": {
        "a": {"run": "delegate", "agents": ["b"], "input": "go", "on": [{"goto": "z"}]},
        "z": {"run": "end", "result": "ok"},
    },
}

# The patterns that need params to run, and the one that needs a third peer.
REGISTERED_PARAMS = {
    "moderated_rounds": {"decider": "b"},
    "state_machine": SIMPLE_TABLE,
    "deterministic_supervised": {"supervisor": "c"},
    "deterministic_verifier": {"verifier": "c"},
}


# What the model says with its first tool call of a turn, for a registered pattern that reads a plan from it.
REGISTERED_FIRST_REPLY = {"plan_execute": '{"plan": [{"tool": "t", "arguments": {}}]}'}


def registered_spec(name: str) -> dict:
    """The spec a registered pattern is run under: its peers, and the params it cannot run without."""
    spec: dict = {
        "communication": {"peers": ["b", "c", "d"] if name == "deterministic_adversarial_debate" else ["b", "c"]}
    }
    if name in REGISTERED_PARAMS:
        spec["design_pattern"] = {"type": name, "params": REGISTERED_PARAMS[name]}
    return spec


def subject_for(cls: type, plugin_name: str, params: dict) -> Subject:
    """The subject of a registered pattern, built the way the kit's registered-pattern test builds it."""
    spec = registered_spec(plugin_name)
    if params:
        spec["design_pattern"] = {"type": plugin_name, "params": params}
    return Subject(
        cls,
        plugin_name,
        spec,
        target=f"{cls.__module__}:{cls.__qualname__}",
        first_reply=REGISTERED_FIRST_REPLY.get(plugin_name),
    )
