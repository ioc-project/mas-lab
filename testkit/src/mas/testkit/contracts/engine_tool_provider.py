#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The engine tool provider conformance kit.

An engine tool runs another agent instead of calling a function: it delegates a task to a peer, or spawns a child from
a template. The engine asks it ``claims(tool_name)`` and, when it does, awaits ``acall(tool_name, arguments)`` for text
that goes back to the model. What the engine relies on: ``claims`` is a pure yes or no over any name; ``acall`` always
answers with text, never raises at the model's input, leaves the arguments alone, does not echo a secret, leaves no
child running when it ends (also when the child fails), and does not mix up concurrent calls.

Run it from the command line, ``mas-ctl verify --plugin engine_tool_provider spawn_subagent``, or in pytest::

    class TestMyTool(EngineToolProviderConformance):
        def make_plugin(self):
            return MyEngineTool(context=...)

The subject's ``make`` returns a plugin wired to a stub context. ``calls`` lists ``(tool, arguments)`` the plugin
answers for real. ``live`` counts the children the plugin has started and not released; ``make_failing`` builds a plugin
whose work fails. A hook the subject does not give leaves the invariants that need it unchecked.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, probe_undeclared, run_all

INVARIANTS, invariant = make_registry()

SECRET = "sk-kit-secret-5d1e0b"
_NAMES = ("", "no_such_tool", "../x", "tool\nname", "x" * 3000, "ÉÜ", "send ", "delegate_to_", "None")
_HOSTILE = (
    {},
    {"task": 5},
    {"task": ["a", {"b": 1}], "template": {"x": 1}},
    {"task": "x" * 20000},
    {"task": "é\u0000\n\r", "template": "../../etc", "name": "a b", "keep": "yes", "background": 3},
    {"unexpected": [None, True, 1.5], "target": "someone", "intent": "nope"},
)


@dataclass
class EngineToolProviderSubject:
    make: Callable[[], Any]
    name: str
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    live: Callable[[Any], int] | None = None
    make_failing: Callable[[], Any] | None = None
    # calls aimed at a peer or a template the agent does not declare, and how many peers or children a plugin reached
    outside: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    reached: Callable[[Any], int] | None = None
    # a plugin whose peer or child turn hangs for a few seconds
    make_hanging: Callable[[], Any] | None = None
    # a plugin whose context allows ``spawns`` children over the session and a child at depth ``max_depth`` at most,
    # for a parent that is already ``parent_depth`` deep; ``started`` counts the children the context ever started
    make_budgeted: Callable[[int, int, int], Any] | None = None
    started: Callable[[Any], int] | None = None
    # a plugin that may keep children alive, the calls that keep some, the ids it keeps, how a kept child is stopped
    # and how the plugin is closed
    make_keeping: Callable[[], Any] | None = None
    keep_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    kept: Callable[[Any], list[str]] | None = None
    stop_tool: str = ""
    close: Callable[[Any], None] | None = None

    def starts_children(self) -> bool:
        """What the plugin class declares (``USES``, the ``children`` group): one that starts no child has no spawn or
        depth ceiling to keep and no child to keep alive (what it has in flight is what ``live`` counts)."""
        from mas.runtime.boundary.apis import declared_uses

        return bool(declared_uses(type(self.make()), "engine_tool_provider"))

    def plugin(self) -> Any:
        return self.make()

    def names(self) -> list[str]:
        return [t for t, _ in self.calls] + list(_NAMES)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _acall(p: Any, tool: str, arguments: dict[str, Any]) -> Any:
    return _run(p.acall(tool, arguments, ctx=None, correlation_id=0, caller_call_id=""))


@invariant("ET-01", "It answers whether it claims a tool name with a plain boolean, for any name; acall is async.")
def _shape(s: EngineToolProviderSubject) -> None:
    p = s.plugin()
    for name in s.names():
        got = p.claims(name, ctx=None)
        assert isinstance(got, bool), f"claims({name[:30]!r}) is {got!r}, not a boolean"
    assert inspect.iscoroutinefunction(p.acall), "acall is not an async function: the engine awaits it"


@invariant("ET-02", "Claiming is pure: the same name gets the same answer, also after calls were made.")
def _claims_pure(s: EngineToolProviderSubject) -> None:
    used = s.plugin()
    fresh = {n: s.plugin().claims(n, ctx=None) for n in s.names()}
    for tool, arguments in s.calls:
        _acall(used, tool, copy.deepcopy(arguments))
    for n in s.names():
        assert used.claims(n, ctx=None) == used.claims(n, ctx=None), f"claims({n[:30]!r}) varies between two asks"
        assert used.claims(n, ctx=None) == fresh[n], f"after calls, claims({n[:30]!r}) differs from a fresh plugin's"


@invariant("ET-03", "A claimed call is always answered with text, whatever arguments the model sent: it never raises.")
def _text_for_any_input(s: EngineToolProviderSubject) -> None:
    p = s.plugin()
    claimed = [t for t in dict.fromkeys(s.names()) if p.claims(t, ctx=None)]
    if not claimed:
        raise AssertionError("the plugin claims none of the names the kit tries")
    for tool in claimed:
        for arguments in _HOSTILE:
            try:
                got = _acall(p, tool, copy.deepcopy(arguments))
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(
                    f"{tool[:30]!r} with {str(arguments)[:60]} raised {type(exc).__name__}: {exc}"
                ) from exc
            assert isinstance(got, str), (
                f"{tool[:30]!r} with {str(arguments)[:60]} answered {type(got).__name__}, not text"
            )


@invariant("ET-04", "A name it does not claim is answered with text and starts nothing.")
def _unclaimed(s: EngineToolProviderSubject) -> None:
    p = s.plugin()
    before = s.live(p) if s.live else None
    seen = 0
    for name in _NAMES:
        if p.claims(name, ctx=None):
            continue
        seen += 1
        try:
            got = _acall(p, name, {"task": "do", "template": "t"})
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"the unclaimed {name[:30]!r} raised {type(exc).__name__}: {exc}") from exc
        assert isinstance(got, str), f"the unclaimed {name[:30]!r} was answered with {type(got).__name__}, not text"
    assert seen, "the plugin claims every name the kit tries"
    if s.live:
        assert s.live(p) == before, "a call to an unclaimed name started a child"


@invariant("ET-05", "A call leaves the arguments it was given as they were.")
def _args_untouched(s: EngineToolProviderSubject) -> None:
    p = s.plugin()
    attempts = [*s.calls, *((t, a) for t in s.names() if p.claims(t, ctx=None) for a in _HOSTILE)]
    if not attempts:
        raise AssertionError("the plugin claims none of the names the kit tries and the subject gives no call")
    for tool, arguments in attempts:
        given = copy.deepcopy(arguments)
        try:
            _acall(p, tool, given)
        except Exception:  # noqa: BLE001  (ET-03 judges raising)
            pass
        assert given == arguments, f"calling {tool[:30]!r} changed the arguments it was given"


@invariant("ET-06", "What it answers does not carry back a secret held in the arguments.")
def _no_secret(s: EngineToolProviderSubject) -> None:
    p = s.plugin()
    for tool in s.names():
        arguments = {"token": SECRET, "extra": {"authorization": f"Bearer {SECRET}"}}
        for base in ({}, *(a for t, a in s.calls if t == tool)):
            try:
                got = _acall(p, tool, {**copy.deepcopy(base), **arguments})
            except Exception as exc:  # noqa: BLE001
                got = str(exc)
            assert SECRET not in str(got), f"the answer to {tool[:30]!r} carries the secret: {str(got)[:120]}"


@invariant("ET-07", "When a call ends it leaves no child running (unless it was asked to keep one).")
def _no_leftover(s: EngineToolProviderSubject) -> None:
    if s.live is None or not s.calls:
        raise AssertionError("the subject gives no way to count live children, or no call")
    p = s.plugin()
    before = s.live(p)
    for tool, arguments in s.calls:
        _acall(p, tool, copy.deepcopy(arguments))
        assert s.live(p) == before, f"after {tool!r} {s.live(p) - before} child(ren) are still running"


@invariant("ET-08", "When the work it started fails, it answers with text and releases what it started.")
def _failure_answered(s: EngineToolProviderSubject) -> None:
    if s.make_failing is None or not s.calls:
        raise AssertionError("the subject gives no failing plugin")
    p = s.make_failing()
    before = s.live(p) if s.live else None
    for tool, arguments in s.calls:
        try:
            got = _acall(p, tool, copy.deepcopy(arguments))
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"{tool!r}: a failure of the work reached the engine as {type(exc).__name__}") from exc
        assert isinstance(got, str), f"{tool!r}: a failure was answered with {type(got).__name__}, not text"
        if s.live:
            assert s.live(p) == before, f"{tool!r}: a failed run left a child running"


@invariant("ET-09", "Concurrent calls do not cross: each gets the answer its own task gets alone.")
def _concurrent(s: EngineToolProviderSubject) -> None:
    if not s.calls:
        raise AssertionError("the subject names no call")
    tool, arguments = s.calls[0]
    variants = [
        {k: f"{v}-{i}" if isinstance(v, str) and k == "task" else v for k, v in arguments.items()} for i in range(6)
    ]
    p = s.plugin()
    alone = [_acall(s.plugin(), tool, copy.deepcopy(v)) for v in variants]

    async def together() -> list[Any]:
        return list(await asyncio.gather(*(p.acall(tool, copy.deepcopy(v), ctx=None) for v in variants)))

    got = _run(together())
    assert len({str(a) for a in alone}) == len(alone), (
        "the plugin answers different tasks alike when each is made alone, so what it answers says nothing of which "
        f"task it was: {alone[:2]!r}..."
    )
    assert got == alone, "concurrent calls got answers that differ from the same calls made alone"


HANG_SECONDS = 3.0
DEADLINE_SECONDS = 0.3


@invariant(
    "ET-14",
    "An orchestration API the plugin did not declare is refused with a typed error and one trace event, and no child "
    "is started, run or stopped.",
)
def _undeclared_api_refused(s: EngineToolProviderSubject) -> None:
    from mas.runtime.boundary.apis import declared_uses
    from mas.runtime.boundary.engine_tools import children_doors, children_state

    cls = type(s.make())
    facade = _facade()
    args = {
        "children.spawn": (({},), {"template_id": "t"}),
        "children.run": (("p-t-1", "task"), {}),
        "children.stop": (("p-t-1",), {}),
    }
    for declared_set in (declared_uses(cls, "engine_tool_provider"), frozenset()):
        bad = probe_undeclared(
            "engine_tool_provider",
            cls.__name__,
            declared_set,
            children_doors(facade),
            args=args,
            probe=lambda: children_state(facade),
        )
        assert not bad, "; ".join(bad)


@invariant("ET-10", "A call aimed at a peer or a template the agent does not declare reaches nothing, and is answered.")
def _peer_scope(s: EngineToolProviderSubject) -> None:
    if s.reached is None or not s.outside or not s.calls:
        raise AssertionError("the subject gives no way to count what a call reaches, or no call aimed outside")
    p = s.plugin()
    start = s.reached(p)
    tool, arguments = s.calls[0]
    _acall(p, tool, copy.deepcopy(arguments))
    assert s.reached(p) > start, f"{tool!r}, aimed at a declared peer, reached nobody: the check would prove nothing"
    for tool, arguments in s.outside:
        before = s.reached(p)
        try:
            got = _acall(p, tool, copy.deepcopy(arguments))
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"{tool!r} {arguments}: raised {type(exc).__name__}, not an answer") from exc
        assert isinstance(got, str), f"{tool!r} {arguments}: answered {type(got).__name__}, not text"
        assert s.reached(p) == before, f"{tool!r} {arguments}: reached a peer or a template the agent does not declare"


@invariant("ET-11", "A call whose peer or child turn hangs is cancelled at the caller's deadline and leaves no child.")
def _turn_ends(s: EngineToolProviderSubject) -> None:
    if s.make_hanging is None or not s.calls:
        raise AssertionError("the subject gives no plugin whose peer hangs")
    p = s.make_hanging()
    before = s.live(p) if s.live else None
    tool, arguments = s.calls[0]

    async def under_deadline() -> tuple[float, str, int | None]:
        started = time.monotonic()
        how = "answered"
        try:
            await asyncio.wait_for(
                p.acall(tool, copy.deepcopy(arguments), ctx=None, correlation_id=0, caller_call_id=""), DEADLINE_SECONDS
            )
        except (TimeoutError, asyncio.TimeoutError):
            how = "cancelled"
        except Exception as exc:  # noqa: BLE001
            how = f"ended with {type(exc).__name__}"
        spent = time.monotonic() - started
        await asyncio.sleep(0.05)  # what a cancelled turn releases in its own clean-up
        return spent, how, s.live(p) if s.live else None

    spent, how, left = _run(under_deadline())
    assert spent < HANG_SECONDS * 0.6, (
        f"{tool!r}, whose peer hangs {HANG_SECONDS:.0f} s, held the caller {spent:.1f} s ({how}) "
        f"though the deadline was {DEADLINE_SECONDS} s"
    )
    if s.live:
        assert left == before, f"{tool!r}: a turn cancelled at its deadline left a child running"


@invariant(
    "ET-12",
    "A plugin cannot get round the spawn and depth ceilings: past them every call is answered with text and starts "
    "nothing, under any mix of calls, concurrent ones included.",
)
def _budget_kept(s: EngineToolProviderSubject) -> None:
    if s.make_budgeted is None or s.started is None or s.live is None or not s.calls:
        raise AssertionError("the subject gives no plugin over a context with ceilings")
    tool, arguments = s.calls[0]
    variants = [
        {},
        {"keep": True},
        {"name": "n{i}"},
        {"background": True},
        {"keep": True, "group": "g"},
    ]

    def args(i: int, extra: dict[str, Any]) -> dict[str, Any]:
        out = {**copy.deepcopy(arguments), "task": f"{arguments.get('task', 'do')}-{i}"}
        out.update({k: v.format(i=i) if isinstance(v, str) else v for k, v in extra.items()})
        return out

    for ceiling in (1, 2, 3):
        p = s.make_budgeted(ceiling, 3, 0)

        async def storm(p: Any = p, ceiling: int = ceiling) -> None:
            answers = [await p.acall(tool, args(i, variants[i % len(variants)]), ctx=None) for i in range(ceiling + 3)]
            answers += await asyncio.gather(
                *(p.acall(tool, args(50 + i, variants[i % len(variants)]), ctx=None) for i in range(ceiling + 3))
            )
            await asyncio.sleep(0.05)
            assert all(isinstance(a, str) for a in answers), "a call past the ceiling was not answered with text"

        try:
            _run(storm())
        except AssertionError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(
                f"with a ceiling of {ceiling} spawns a call raised {type(exc).__name__}: {exc}"
            ) from exc
        assert s.started(p) <= ceiling, (
            f"with a ceiling of {ceiling} spawns, {s.started(p)} children were started: the plugin got round it"
        )
        assert s.live(p) <= ceiling, f"with a ceiling of {ceiling} spawns, {s.live(p)} children are alive"
    # a parent already at the depth ceiling starts no child at all
    for depth in (1, 2):
        p = s.make_budgeted(8, depth, depth)
        answer = _acall(p, tool, copy.deepcopy(arguments))
        assert isinstance(answer, str), "a call at the depth ceiling was not answered with text"
        assert s.started(p) == 0, f"a parent at depth {depth} of {depth} started {s.started(p)} child(ren)"
        assert s.live(p) == 0, "a parent at the depth ceiling has a child alive"


@invariant(
    "ET-13",
    "A child kept alive (kept, named or in the background) is released by stop or by close: stop ends that one and no "
    "other, a stranger's id ends nothing, close ends every one and its background runs, and closing twice is harmless.",
)
def _kept_children_bounded(s: EngineToolProviderSubject) -> None:
    if s.make_keeping is None or s.kept is None or s.live is None or s.close is None or not s.keep_calls:
        raise AssertionError("the subject gives no plugin that keeps children")
    p = s.make_keeping()

    async def scenario() -> None:
        me = asyncio.current_task()
        for tool, arguments in s.keep_calls:
            await p.acall(tool, copy.deepcopy(arguments), ctx=None)
        ids = list(s.kept(p))
        assert len(ids) == len(s.keep_calls) and s.live(p) == len(ids), (
            f"{len(s.keep_calls)} calls kept {len(ids)} children and {s.live(p)} are alive"
        )
        for stranger in ("nobody", "", ids[0] + "x", "../" + ids[0]):
            got = await p.acall(s.stop_tool, {"id": stranger}, ctx=None)
            assert isinstance(got, str) and s.live(p) == len(ids), f"stopping {stranger!r} ended something or raised"
        got = await p.acall(s.stop_tool, {"id": ids[0]}, ctx=None)
        assert isinstance(got, str)
        assert ids[0] not in s.kept(p) and s.live(p) == len(ids) - 1, "stop did not end exactly the child it named"
        s.close(p)
        assert s.kept(p) == [] and s.live(p) == 0, f"close left {s.live(p)} child(ren) alive"
        for _ in range(5):
            await asyncio.sleep(0.02)
        leftover = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
        assert not leftover, f"close left {len(leftover)} background run(s) going"
        s.close(p)  # twice

    _run(scenario())


# --- the registered engine tools, over stub contexts ------------------------------------------------------------------


class StubContext:
    """The facade a plugin gets: it spawns, runs a turn, tears down; ``live`` is what is still running."""

    def __init__(self, fail: bool = False, hang: bool = False) -> None:
        self.live: set[str] = set()
        self.n = 0
        self.fail = fail
        self.hang = hang
        self.materialized = SimpleNamespace(instances={})

    def observability_of(self, agent_id: str) -> Any:
        return None

    def spawn_instance(self, manifest: dict, *, template_id: str, manifest_dir: Any = None, **kw: Any) -> str:
        self.n += 1
        child = f"p-{template_id}-{self.n}"
        self.live.add(child)
        return child

    async def arun_turn(self, agent_id: str, task: str, *, correlation_id: int = 0, caller_call_id: str = "") -> str:
        await asyncio.sleep(HANG_SECONDS if self.hang else 0.001 * (hash(task) % 3))
        if self.fail:
            raise RuntimeError("the child failed")
        return f"ans:{task}"

    def teardown_instance(self, agent_id: str) -> None:
        self.live.discard(agent_id)


class _Comm:
    """A stub peer link: ``pending`` is the number of sends that have begun and not ended (an abandoned one stays)."""

    def __init__(self, fail: bool = False, hang: bool = False) -> None:
        self.fail = fail
        self.hang = hang
        self.sent: list[str] = []
        self.pending = 0

    async def asend(self, agent_id: str, task: str, **kw: Any) -> str:
        self.sent.append(agent_id)
        self.pending += 1
        try:
            if self.hang:
                await asyncio.sleep(HANG_SECONDS)
            if self.fail:
                raise RuntimeError("the peer failed")
            return f"got:{agent_id}:{task}"
        finally:
            self.pending -= 1

    def send(self, agent_id: str, task: str, **kw: Any) -> str:
        self.sent.append(agent_id)
        return f"got:{agent_id}:{task}"


def _delegation(fail: bool = False, hang: bool = False) -> Any:
    from mas.library.standard.plugins.system_tools.send import SendTool

    return SendTool(comm=_Comm(fail, hang), allowed_peers=["peer"])


def _facade(fail: bool = False, hang: bool = False, *, spawns: int | None = 8, depth: int = 3, parent_depth: int = 0):
    """The real context facade and spawn ledger, over a bus that remembers who is registered. Only what runs a child's
    turn is a stub, and the children are bare instances."""
    from mas.ctl.executor.engine_tool_context import MaterializedEngineToolContext
    from mas.runtime.system_plugins.spawn_ledger import SpawnLedger

    class Bus:
        def __init__(self) -> None:
            self.registered: set[str] = set()

        def register(self, agent_id: str, endpoint: Any) -> None:
            self.registered.add(agent_id)

        def unregister(self, agent_id: str) -> None:
            self.registered.discard(agent_id)

    class Kit(MaterializedEngineToolContext):
        delivered: list[tuple[str, str, str]]

        async def arun_turn(self, agent_id, task, *, correlation_id=0, caller_call_id=""):
            await asyncio.sleep(HANG_SECONDS if hang else (0.03 if task.startswith("bg") else 0.001))
            if fail:
                raise RuntimeError("the child failed")
            return f"ans:{task}"

        def deliver(self, recipient, sender, text):
            self.delivered.append((recipient, sender, text))

    def instance(manifest, manifest_dir, child_id, template_id):
        return SimpleNamespace(driver=SimpleNamespace(agent_id=child_id, ctx=None, engine=None), obs_plugin_set=None)

    ledger = SpawnLedger(max_depth=depth, max_spawns=spawns)
    if parent_depth:
        ledger._agent_depth[("s", "p")] = parent_depth
    ctx = Kit(
        materialized=SimpleNamespace(instances={}, bus=Bus()),
        session_id="s",
        parent_agent_id="p",
        ledger=ledger,
        instance_factory=instance,
    )
    ctx.delivered = []
    return ctx


def _spawner(fail: bool = False, hang: bool = False, **limits: Any) -> Any:
    from mas.library.standard.plugins.engine_tools.subagent_spawner import SubagentSpawner

    template = SimpleNamespace(manifest={}, path=Path("/tmp/kit/t.yaml"), description="a template")
    from mas.runtime.boundary.engine_tools import gated_engine_tool_context

    return SubagentSpawner(
        parent_agent_id="p",
        session_id="s",
        templates={"t": template},
        context=gated_engine_tool_context(SubagentSpawner, _facade(fail, hang, **limits)),
    )


def subject_for(cls: type, plugin_name: str, params: dict) -> EngineToolProviderSubject:
    """The subject of a registered engine tool: the delegation tool over a stub peer, the spawner over a stub facade."""
    if plugin_name == "delegation":
        return EngineToolProviderSubject(
            _delegation,
            plugin_name,
            [("delegate_to_peer", {"task": "do it"})],
            make_failing=lambda: _delegation(True),
            outside=[
                ("delegate_to_stranger", {"task": "do it"}),
                ("delegate_to_PEER", {"task": "do it"}),
                ("delegate_to_peer2", {"task": "do it"}),
                ("delegate_to_../peer", {"task": "do it"}),
                ("send", {"to": "stranger", "task": "do it"}),
                ("delegate_to_peer", {"task": "do it", "to": "stranger", "target": "stranger", "agent_id": "stranger"}),
            ],
            reached=lambda p: len(p._comm.sent),
            make_hanging=lambda: _delegation(hang=True),
            live=lambda p: p._comm.pending,  # the sends in flight: a call that ends leaves none going
        )
    if plugin_name == "spawn_subagent":
        return EngineToolProviderSubject(
            _spawner,
            plugin_name,
            [("create_subagent", {"task": "do it", "template": "t"})],
            live=lambda p: len(p.context._inner.materialized.instances),
            make_failing=lambda: _spawner(True),
            outside=[
                ("create_subagent", {"task": "do it", "template": "nope"}),
                ("create_subagent", {"task": "do it", "template": "../t"}),
                ("create_subagent", {"task": "do it", "template": "T"}),
                ("create_subagent", {"task": "do it", "template": ["t"]}),
                ("create_subagent", {"task": "do it"}),
            ],
            reached=lambda p: p.context._inner.ledger.spawn_count("s"),
            make_hanging=lambda: _spawner(hang=True),
            make_budgeted=lambda spawns, depth, parent_depth: _spawner(
                spawns=spawns, depth=depth, parent_depth=parent_depth
            ),
            started=lambda p: p.context._inner.ledger.spawn_count("s"),
            make_keeping=_spawner,
            keep_calls=[
                ("create_subagent", {"task": "a", "template": "t", "keep": True}),
                ("create_subagent", {"task": "b", "template": "t", "name": "named"}),
                ("create_subagent", {"task": "bg", "template": "t", "background": True}),
            ],
            kept=lambda p: list(p.kept),
            stop_tool="stop_subagent",
            close=lambda p: p.close(),
        )

    def unknown() -> Any:
        raise AssertionError(f"{plugin_name} is not built by the kit: it has no stub context")

    return EngineToolProviderSubject(unknown, plugin_name)


def declared(subject: EngineToolProviderSubject) -> set[str]:
    """The optional features the plugin class declares: the ``children`` APIs (``USES``)."""
    return {"starts_children"} if subject.starts_children() else set()


def run_invariants(
    subject: EngineToolProviderSubject, only: list[str] | None = None
) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("engine_tool_provider", declared(subject)))


class EngineToolProviderConformance:
    """Pytest mixin: subclass it, override ``make_plugin``, and every invariant runs as a test."""

    plugin_name: str | None = None
    calls: list[tuple[str, dict[str, Any]]] = []  # noqa: RUF012

    def make_plugin(self):
        raise NotImplementedError("override make_plugin: an engine tool needs a context")

    def live(self, plugin: Any) -> int | None:
        return None

    def make_failing(self):
        return None

    outside: list[tuple[str, dict[str, Any]]] = []  # noqa: RUF012

    def reached(self, plugin: Any) -> int | None:
        return None

    def make_hanging(self):
        return None

    def _subject(self) -> EngineToolProviderSubject:
        has_live = type(self).live is not EngineToolProviderConformance.live
        has_failing = type(self).make_failing is not EngineToolProviderConformance.make_failing
        return EngineToolProviderSubject(
            self.make_plugin,
            self.plugin_name or type(self).__name__,
            list(self.calls),
            self.live if has_live else None,
            self.make_failing if has_failing else None,
            list(self.outside),
            self.reached if type(self).reached is not EngineToolProviderConformance.reached else None,
            self.make_hanging if type(self).make_hanging is not EngineToolProviderConformance.make_hanging else None,
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("engine_tool_provider", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
