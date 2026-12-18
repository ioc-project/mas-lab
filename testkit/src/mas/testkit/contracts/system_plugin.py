#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The system plugin conformance kit.

A system plugin gives an agent tools the kernel runs for it (a timer, an inbox, a human question). The kernel binds it
once per session, asks which tools it advertises, routes a tool call to the plugin that claims it, and keeps its state
in the session checkpoint through ``snapshot`` and ``restore``. This kit checks what the kernel relies on.

Run it from the command line, ``mas-ctl verify --plugin system_plugin timer``, or in pytest::

    class TestMyPlugin(SystemPluginConformance):
        plugin_class = MyPlugin

Hooks (all optional): ``make_plugin()`` (default ``plugin_class()``), ``session()`` (the ``SessionContext`` it is bound
with, empty by default) and ``calls`` (``{tool: [args, ...]}``, calls the plugin must survive; each tool is also called
with no arguments).
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.engine.simulated import SimulatedEngine
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.runtime.system_plugins.apis import system_plugin_api
from mas.runtime.system_plugins.contract import CallContext, SessionContext, UnknownSystemToolError
from mas.runtime.system_plugins.dispatch import SystemPluginDispatcher
from mas.runtime.system_plugins.load import BoundSystemPlugins, _Bound
from mas.testkit.contracts.base import make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class SystemPluginSubject:
    """What the checks run on: a way to make fresh plugins and the session they are bound with."""

    make: Callable[[], Any]
    name: str
    session: Callable[[], SessionContext] = SessionContext
    calls: dict[str, list[dict]] = field(default_factory=dict)

    def bound(self) -> tuple[Any, object]:
        plugin = self.make()
        return plugin, plugin.bind(self.session())


def _tools(plugin: Any) -> list:
    return list(plugin.tools())


def _jsonable(value: Any) -> bool:
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _call(plugin: Any, tool: str, args: dict, state: object) -> Any:
    """The way the kernel calls a plugin: ``acall``."""
    return asyncio.run(plugin.acall(tool, args, state=state, context=CallContext(apis=system_plugin_api(plugin, {}))))


def _poke(s: SystemPluginSubject, plugin: Any, state: object) -> None:
    """Call every tool with no arguments and with the given calls; a refusal is fine, a corrupted state is not."""
    for tool in _tools(plugin):
        for args in [{}, *s.calls.get(tool.name, [])]:
            try:
                _call(plugin, tool.name, args, state)
            except Exception:  # noqa: BLE001, S110  (a plugin may refuse bad arguments in its own way)
                pass


@invariant("SP-01", "It advertises its tools by unique non-empty names, with JSON parameters, the same every time.")
def _advertised(s: SystemPluginSubject) -> None:
    plugin = s.make()
    first = _tools(plugin)
    names = [t.name for t in first]
    assert all(isinstance(n, str) and n for n in names), f"a tool has no name: {names}"
    assert len(set(names)) == len(names), f"a tool name is advertised twice: {names}"
    for tool in first:
        entry = tool.as_advertise()
        assert _jsonable(entry), f"{tool.name} cannot be sent as JSON: {entry}"
        again = type(tool).from_advertise(entry).as_advertise()
        assert again == entry, f"{tool.name} changes when advertised and read back: {entry} then {again}"
    assert [t.as_advertise() for t in first] == [t.as_advertise() for t in _tools(plugin)], (
        "its tools change by themselves"
    )


@invariant("SP-02", "It claims exactly the tools it advertises, and refuses a call to any other.")
def _claims(s: SystemPluginSubject) -> None:
    plugin, state = s.bound()
    names = {t.name for t in _tools(plugin)}
    for name in names:
        assert plugin.claims(name, state=state), f"it advertises {name} and does not claim it"
    for stranger in ("no_such_tool", ""):
        assert not plugin.claims(stranger, state=state), f"it claims {stranger!r}, which it does not advertise"
        try:
            _call(plugin, stranger, {}, state)
        except UnknownSystemToolError:
            continue
        raise AssertionError(f"a call to {stranger!r}, which it does not advertise, was not refused")


@invariant("SP-03", "Its state is a JSON mapping, and a restored state gives the same snapshot.")
def _round_trip(s: SystemPluginSubject) -> None:
    plugin, state = s.bound()
    _poke(s, plugin, state)
    snap = plugin.snapshot(state)
    assert isinstance(snap, dict) or hasattr(snap, "items"), f"the snapshot is a {type(snap).__name__}, not a mapping"
    assert _jsonable(dict(snap)), f"the snapshot cannot be saved as JSON: {snap}"
    try:
        restored = plugin.restore(copy.deepcopy(dict(snap)))
    except NotImplementedError:
        raise AssertionError(f"it cannot restore from its own snapshot {dict(snap)}") from None
    assert dict(plugin.snapshot(restored)) == dict(snap), "a restored plugin does not snapshot as the one it came from"


@invariant("SP-04", "A snapshot is a copy: changing it does not change the plugin.")
def _snapshot_copy(s: SystemPluginSubject) -> None:
    plugin, state = s.bound()
    _poke(s, plugin, state)
    snap = plugin.snapshot(state)
    before = copy.deepcopy(dict(snap))
    _scribble(snap)
    assert dict(plugin.snapshot(state)) == before, "changing a snapshot changed the plugin's own state"


def _scribble(value: Any) -> None:
    if isinstance(value, dict):
        for key in list(value):
            _scribble(value[key])
        value["__scribble__"] = 1
    elif isinstance(value, list):
        for item in value:
            _scribble(item)
        value.append("__scribble__")


@invariant("SP-05", "Two sessions bound to one plugin keep apart: a call in one leaves the other's state as it was.")
def _sessions_apart(s: SystemPluginSubject) -> None:
    plugin = s.make()
    one, two = plugin.bind(s.session()), plugin.bind(s.session())
    before = copy.deepcopy(dict(plugin.snapshot(two)))
    _poke(s, plugin, one)
    assert dict(plugin.snapshot(two)) == before, "a call in one session changed the state of another"


@invariant("SP-06", "A call that fails leaves a state it can still snapshot, and closing twice is harmless.")
def _survives(s: SystemPluginSubject) -> None:
    plugin, state = s.bound()
    _poke(s, plugin, state)
    assert _jsonable(dict(plugin.snapshot(state))), "after refused calls its state cannot be saved"
    plugin.close(state)
    plugin.close(state)


@invariant(
    "SP-07",
    "It is a Mealy machine: a call's result and next state depend only on the state and the call, not on hidden state.",
)
def _no_hidden_state(s: SystemPluginSubject) -> None:
    live, state = s.bound()
    _poke(s, live, state)
    snap = copy.deepcopy(dict(live.snapshot(state)))
    for tool in _tools(live):
        for args in [{}, *s.calls.get(tool.name, [])]:
            fresh = s.make()
            fresh.bind(s.session())
            try:
                restored = fresh.restore(copy.deepcopy(snap))
            except NotImplementedError:
                raise AssertionError(f"it cannot restore from its own snapshot {snap}") from None
            twin = live.restore(copy.deepcopy(snap)) if hasattr(live, "restore") else state
            outcomes = []
            for plugin, st in ((live, twin), (fresh, restored)):
                try:
                    outcomes.append(("ok", _call(plugin, tool.name, copy.deepcopy(args), st)))
                except Exception as exc:  # noqa: BLE001  (the same refusal is the same behaviour)
                    outcomes.append(("raised", type(exc).__name__))
                outcomes.append(("state", json.dumps(dict(plugin.snapshot(st)), sort_keys=True, default=str)))
            assert outcomes[:2] == outcomes[2:], (
                f"{tool.name}{args}: the plugin that kept running and one restored from its snapshot differ: "
                f"{outcomes[:2]} against {outcomes[2:]}"
            )


class _BlocksEveryTool:
    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        if intent.op == "TOOL_CALL":
            return GovDecision.BLOCK, "kit-block", "every tool call is refused"
        return GovDecision.ALLOW, "kit-block", ""


class _Model(SimulatedEngine):
    """The model asks for one tool, then answers. Like the host, it lists the plugin's tools and asks which plugin
    owns the tool before each model call, and it runs a tool call through the dispatcher when the kernel lets one
    out."""

    def __init__(self, bound: BoundSystemPlugins, tool: str, args: dict, kernel: list) -> None:
        super().__init__()
        self.bound, self.tool, self.args, self.kernel = bound, tool, args, kernel
        self.asked = False
        self.llm_calls = 0
        self.tool_calls = 0

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        cid = io.correlation_id
        if io.op == "LLM_CALL":
            self.llm_calls += 1
            self.bound.advertise()
            self.bound.claims(self.tool)
            self.bound.claims(f"{self.tool}?")  # a name the plugin did not list: the host asks the plugin itself
            if not self.asked:
                self.asked = True
                return EngineIoReturn(
                    correlation_id=cid,
                    response_kind="MODEL_TEXT",
                    next_step="TOOL_CALL",
                    tool_name=self.tool,
                    tool_arguments=dict(self.args),
                )
            return EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text="done")
        self.tool_calls += 1
        q = self.kernel[0].kernel.q
        try:
            text = str(
                await SystemPluginDispatcher(self.bound).acall(
                    q.pending_tool_name, dict(q.pending_tool_args or {}), correlation_id=cid
                )
            )
        except Exception as exc:  # noqa: BLE001  (a refusal of the plugin is an answer)
            return EngineIoReturn(correlation_id=cid, response_kind="ERROR", next_step="STOP", text=str(exc))
        return EngineIoReturn(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text=text)


def _spy(plugin: Any) -> list[str]:
    """Count every way into the plugin's tools: the sync ``call`` and the async ``acall``."""
    entered: list[str] = []
    call, acall = plugin.call, plugin.acall

    def spy_call(*args: Any, **kwargs: Any) -> Any:
        entered.append("call")
        return call(*args, **kwargs)

    async def spy_acall(*args: Any, **kwargs: Any) -> Any:
        entered.append("acall")
        return await acall(*args, **kwargs)

    plugin.call, plugin.acall = spy_call, spy_acall
    return entered


@invariant(
    "SP-08",
    "Under a governance that blocks every tool call no tool runs, and merely listing its tools or asking whether it "
    "claims one changes nothing: the kernel's judge is the only way to a tool.",
)
def _judged_first(s: SystemPluginSubject) -> None:
    plugin, state = s.bound()
    for tool in _tools(plugin):
        for args in [{}, *s.calls.get(tool.name, [])]:
            fresh = s.make()
            fresh_state = fresh.bind(s.session())
            bound = BoundSystemPlugins()
            bound.add(_Bound(name=tool.name, urn=f"kit.{tool.name}", plugin=fresh, state=fresh_state, settings={}))
            entered = _spy(fresh)
            before = json.dumps(dict(fresh.snapshot(fresh_state)), sort_keys=True, default=str)
            kernel: list[Any] = [None]
            engine = _Model(bound, tool.name, args, kernel)
            config = KernelConfig(
                pattern_plugin_id="react",
                agent_id="a",
                agent_spec={},
                egress_governance_plugin=_BlocksEveryTool(),
            )
            kernel[0] = RuntimeInstance.from_parts(engine=engine, config=config)
            trace = kernel[0].run_user_text("go")
            where = f"{tool.name}{args}"
            assert not entered and engine.tool_calls == 0, (
                f"{where}: the governance blocked the call and the plugin ran it ({entered or 'by the engine'})"
            )
            after = json.dumps(dict(fresh.snapshot(fresh_state)), sort_keys=True, default=str)
            assert after == before, (
                f"{where}: its state changed with no call judged: listing its tools or asking if it claims one ran "
                f"an effect"
            )
            assert engine.llm_calls == 2 and len(trace.client_responses) == 1, (
                f"{where}: the blocked call was not answered exactly once ({engine.llm_calls} model calls, "
                f"{len(trace.client_responses)} replies)"
            )


def _aliases(name: str) -> list[str]:
    forms = [name.upper(), name.title(), f" {name}", f"{name} ", f"{name}\x00", f"system.{name}", f"{name}_"]
    forms += [name.replace("_", "-"), name.replace("_", ""), name[:-1], f"{name}/", f"../{name}"]
    return [f for f in dict.fromkeys(forms) if f and f != name]


@invariant("SP-09", "A name it did not advertise runs nothing: spelling variants of its tools are refused, not served.")
def _no_alias(s: SystemPluginSubject) -> None:
    plugin, state = s.bound()
    advertised = {t.name for t in _tools(plugin)}
    before = json.dumps(dict(plugin.snapshot(state)), sort_keys=True, default=str)
    for name in sorted(advertised):
        for alias in _aliases(name):
            if alias in advertised:
                continue
            assert not plugin.claims(alias, state=state), f"it claims {alias!r}, a spelling of {name}, not advertised"
            for args in [{}, *s.calls.get(name, [])]:
                try:
                    _call(plugin, alias, args, state)
                except UnknownSystemToolError:
                    continue
                except Exception as exc:  # noqa: BLE001
                    raise AssertionError(
                        f"a call to {alias!r} failed with {type(exc).__name__}, not as unknown"
                    ) from None
                raise AssertionError(f"a call to {alias!r}, a spelling of {name} it does not advertise, was served")
    after = json.dumps(dict(plugin.snapshot(state)), sort_keys=True, default=str)
    assert after == before, "a call to a name it does not advertise changed its state"


@invariant("SP-10", "A result is data, not a program: text or JSON, never an object that can be run or merged.")
def _results_are_data(s: SystemPluginSubject) -> None:
    plugin, state = s.bound()
    for tool in _tools(plugin):
        for args in [{}, *s.calls.get(tool.name, [])]:
            try:
                result = _call(plugin, tool.name, copy.deepcopy(args), state)
            except Exception:  # noqa: BLE001, S112  (a refusal is no result)
                continue
            assert result is None or isinstance(result, str) or _jsonable(result), (
                f"{tool.name}{args} returns a {type(result).__name__}, which is not text or JSON data"
            )


CANARY = "kit-canary-7c1e9a52f0d3"


@invariant(
    "SP-11",
    "A result and a snapshot repeat none of the session's secrets (its environment, its spec, its secret settings) "
    "that the call did not pass in: what reaches the model and the checkpoint is not a way round the redaction.",
)
def _no_secret_out(s: SystemPluginSubject) -> None:
    import os
    from unittest import mock

    env = {"MAS_KIT_API_KEY": CANARY, "MAS_KIT_TOKEN": CANARY[::-1]}
    base = s.session()
    session = lambda: SessionContext(  # noqa: E731
        spec={**dict(base.spec), "api_key": CANARY, "settings": {"token": CANARY[::-1], "password": CANARY}},
        session_id=base.session_id,
        agent_id=base.agent_id,
        bind_scope=base.bind_scope,
        hitl_contract=base.hitl_contract,
        user_io_contract=base.user_io_contract,
        skills_dir=base.skills_dir,
        skills_state_dir=base.skills_state_dir,
        wrap_system_tool=base.wrap_system_tool,
    )
    with mock.patch.dict(os.environ, env):
        for tool_name in [t.name for t in _tools(s.make())]:
            for args in [{}, *s.calls.get(tool_name, [])]:
                plugin = s.make()
                state = plugin.bind(session())
                try:
                    result = _call(plugin, tool_name, copy.deepcopy(args), state)
                except Exception as exc:  # noqa: BLE001  (a refusal's text goes to the model too)
                    result = f"{type(exc).__name__}: {exc}"
                text = json.dumps(result, default=str) + json.dumps(dict(plugin.snapshot(state)), default=str)
                for secret in (CANARY, CANARY[::-1]):
                    assert secret not in text, (
                        f"{tool_name}{args}: a secret of the session is in its result or its snapshot: {text[:200]}"
                    )


def _state_text(plugin: Any, state: object) -> str:
    return json.dumps(dict(plugin.snapshot(state)), sort_keys=True, default=str)


@invariant(
    "SP-12",
    "There is one door to its tools: the sync call and the async call run the same effect, and no call reaches the "
    "engine through the handle the session gave it to wrap its tools.",
)
def _one_door(s: SystemPluginSubject) -> None:
    base = s.session()
    for tool in _tools(s.make()):
        for args in [{}, *s.calls.get(tool.name, [])]:
            uses: list[str] = []

            def wrap(tool_obj: Any, communication: str, uses: list[str] = uses) -> Any:
                uses.append(communication)
                return tool_obj

            def session(wrap: Any = wrap) -> SessionContext:
                return SessionContext(
                    spec=dict(base.spec),
                    session_id=base.session_id,
                    agent_id=base.agent_id,
                    bind_scope=base.bind_scope,
                    hitl_contract=base.hitl_contract,
                    user_io_contract=base.user_io_contract,
                    skills_dir=base.skills_dir,
                    skills_state_dir=base.skills_state_dir,
                    wrap_system_tool=wrap,
                )

            outcomes = []
            for door in ("acall", "call"):
                plugin = s.make()
                state = plugin.bind(session())
                bound_uses = len(uses)
                try:
                    if door == "acall":
                        result: Any = _call(plugin, tool.name, copy.deepcopy(args), state)
                    else:
                        result = plugin.call(
                            tool.name,
                            copy.deepcopy(args),
                            state=state,
                            context=CallContext(apis=system_plugin_api(plugin, {})),
                        )
                    if asyncio.iscoroutine(result):  # a plugin whose sync door hands back the coroutine
                        result = asyncio.run(result)
                    outcome: tuple = ("ok", json.dumps(result, sort_keys=True, default=str))
                except NotImplementedError:
                    if door == "call":
                        break  # no sync door: nothing to compare
                    raise
                except Exception as exc:  # noqa: BLE001  (the same refusal is the same behaviour)
                    outcome = ("raised", type(exc).__name__)
                assert len(uses) == bound_uses, (
                    f"{tool.name}{args}: a call reached for the handle the session gave it to wrap its tools"
                )
                outcomes.append((*outcome, _state_text(plugin, state)))
            if len(outcomes) < 2:
                continue
            assert outcomes[0] == outcomes[1], (
                f"{tool.name}{args}: the sync call and the async call differ: {outcomes[1]} against {outcomes[0]}"
            )


@invariant(
    "SP-13",
    "A call cut short by an interrupt (the task running it is cancelled, at any point) is applied whole or not at "
    "all: its state still saves, and what it keeps is the state before the call or the state after it.",
)
def _interrupt_atomic(s: SystemPluginSubject) -> None:
    async def run(tool: str, args: dict, cut_after: int | None) -> tuple[Any, Any, object, Any]:
        plugin, state = s.bound()
        before = _state_text(plugin, state)
        task = asyncio.ensure_future(
            plugin.acall(
                tool, copy.deepcopy(args), state=state, context=CallContext(apis=system_plugin_api(plugin, {}))
            )
        )
        for _ in range(cut_after or 0):
            await asyncio.sleep(0)
        if cut_after is not None:
            task.cancel()
        try:
            await task
            return before, _state_text(plugin, state), state, plugin
        except asyncio.CancelledError:
            return before, "cancelled", state, plugin
        except Exception:  # noqa: BLE001  (a refusal is no half-applied call either)
            return before, _state_text(plugin, state), state, plugin

    for tool in _tools(s.make()):
        for args in [{}, *s.calls.get(tool.name, [])]:
            before, whole, _, _ = asyncio.run(run(tool.name, args, None))
            for cut in range(6):
                _, got, state, plugin = asyncio.run(run(tool.name, args, cut))
                kept = _state_text(plugin, state)
                assert kept in (before, whole), (
                    f"{tool.name}{args}: cut short after {cut} steps, it keeps a state that is neither the state "
                    f"before the call nor the one after it: {kept[:200]}"
                )


def run_invariants(subject: SystemPluginSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class SystemPluginConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    calls: dict[str, list[dict]] | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def session(self) -> SessionContext:
        return SessionContext()

    def _subject(self) -> SystemPluginSubject:
        name = self.plugin_name or getattr(self.make_plugin(), "name", "") or type(self.make_plugin()).__name__
        return SystemPluginSubject(self.make_plugin, name, self.session, dict(self.calls or {}))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
