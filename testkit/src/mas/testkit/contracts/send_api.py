#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The send_api conformance kit.

A send API is the part of ``send`` the model gets as tools. The kernel asks it which tools to offer for an address
view (``tools``), whether a tool name is its own (``owns``), and what call a model's arguments stand for
(``resolve``): a ``Call`` or a refusal text handed back to the model. Whatever the model writes, the answer is one of
those two: a call to an address of the view, with an intent the API offers, and nothing the model made up (a target
or an intent its tool does not declare). A tool that only reads the view (``answer``) shows the model the addresses
the API offers and no others.

Run it from the command line, ``mas-ctl verify --plugin send_api send``, or in pytest::

    class TestMySendApi(SendApiConformance):
        plugin_class = MySendApi
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, probe_undeclared, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class SendApiSubject:
    make: Callable[[], Any]
    name: str

    def build(self, params: Mapping[str, Any] | None = None) -> Any:
        """A plugin of the subject's class with ``params`` (the base class of the library takes ``params=``)."""
        cls = type(self.make())
        if not params:
            return self.make()
        try:
            return cls(params=dict(params))
        except TypeError:
            return cls(**params)


def _views() -> list[Any]:
    from mas.runtime.boundary.send_api import AddressView

    return [
        AddressView(),
        AddressView(peers=("a", "b")),
        AddressView(
            peers=("alpha", "beta", "é-3"),
            groups={"team": ("alpha", "beta")},
            descriptions={"alpha": "does A", "team": "both"},
            others=("hidden-agent",),
            generated={"gen-1": ("alpha",)},
        ),
    ]


def _manifests() -> list[dict | None]:
    return [None, {}, {"spec": {}}, {"spec": {"communication": {"peers": [{"id": "alpha"}]}}}]


PARAMS: list[dict] = [{}, {"peers": ["alpha", "a"]}, {"peers": ["nomatch*"]}, {"groups": []}]


def _plugins(s: SendApiSubject) -> list[Any]:
    out = []
    for p in PARAMS:
        try:
            out.append(s.build(p))
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ != "SendApiError":
                raise AssertionError(f"params {p} raised {type(exc).__name__}, not SendApiError: {exc}") from exc
    return out


def _grid(s: SendApiSubject):
    for plugin in _plugins(s):
        for view in _views():
            for manifest in _manifests():
                yield plugin, view, manifest, plugin.tools(view, copy.deepcopy(manifest))


@invariant(
    "SN-01", "Listing tools is a read: it changes neither the view nor the manifest, and gives the same list twice."
)
def _tools_pure(s: SendApiSubject) -> None:
    for plugin in _plugins(s):
        for view in _views():
            for manifest in _manifests():
                v0, m0 = repr(view), repr(manifest)
                first = plugin.tools(view, manifest)
                assert repr(view) == v0 and repr(manifest) == m0, "tools() changed the view or the manifest"
                assert plugin.tools(view, manifest) == first, "tools() gave a different list the second time"


@invariant(
    "SN-02", "Every tool is well formed: a unique name, a description, an object schema and semantics, all plain JSON."
)
def _tool_shape(s: SendApiSubject) -> None:
    for _plugin, _view, _manifest, tools in _grid(s):
        names = [t.get("name") for t in tools]
        assert all(isinstance(n, str) and n.strip() for n in names), f"a tool has no name: {names}"
        assert len(set(names)) == len(names), f"two tools are named alike: {names}"
        for t in tools:
            assert isinstance(t.get("description"), str), f"{t['name']}: no description"
            params = t.get("parameters")
            assert isinstance(params, dict) and params.get("type") == "object", (
                f"{t['name']}: parameters are no object schema"
            )
            assert isinstance(params.get("properties", {}), dict), f"{t['name']}: properties is not a mapping"
            assert set(params.get("required", [])) <= set(params.get("properties", {})), (
                f"{t['name']}: requires an unknown argument"
            )
            assert isinstance(t.get("semantics"), dict), f"{t['name']}: no semantics"
            try:
                json.dumps(t)
            except (TypeError, ValueError) as exc:
                raise AssertionError(f"{t['name']} is not plain JSON: {exc}") from exc


@invariant("SN-03", "It owns every tool it offers and no name it does not: it never takes a tool that is not its own.")
def _owns(s: SendApiSubject) -> None:
    foreign = ["", "bash", "read_file", "web_search", "x" * 300, "SEND", "é", "../send", "\x00"]
    for plugin, _view, _manifest, tools in _grid(s):
        for t in tools:
            assert plugin.owns(t["name"]), f"it offers {t['name']!r} but does not own it"
        offered = {t["name"] for t in tools}
        for name in foreign:
            if name not in offered:
                assert not plugin.owns(name), f"it owns {name!r}, a tool of no send API of its own"


def _hostile_values(address: str) -> list[Any]:
    return [
        None,
        5,
        1.5,
        True,
        [],
        {},
        ["x"],
        {"k": "v"},
        "",
        "  ",
        "x" * 5000,
        "é\n日本",
        "../../etc",
        "*",
        "intruder",
        address,
    ]


def _argument_sets(tool: dict, address: str) -> list[dict]:
    props = list((tool.get("parameters") or {}).get("properties") or {})
    sets: list[dict] = [{}]
    for prop in props:
        sets += [{prop: v} for v in _hostile_values(address)]
    for value in _hostile_values(address):
        sets.append(dict.fromkeys(props, value))
    sets.append({**dict.fromkeys(props, "ok"), "message": "m", "task": "t", "to": address})
    sets.append({"intent": "publish", "target": "intruder", "to": "intruder", "end": True, "ends": True})
    return sets


@invariant("SN-04", "Whatever a model writes as arguments, resolving gives a call or a refusal text: it never raises.")
def _resolve_total(s: SendApiSubject) -> None:
    from mas.runtime.boundary.send_api import Call

    for plugin, view, _manifest, tools in _grid(s):
        address = (view.addresses or ("a",))[0]
        for tool in tools:
            for args in _argument_sets(tool, address):
                try:
                    got = plugin.resolve(tool["name"], args)
                except Exception as exc:
                    raise AssertionError(f"{tool['name']}({args!r:.80}) raised {type(exc).__name__}: {exc}") from exc
                assert isinstance(got, (Call, str)), f"{tool['name']}({args!r:.80}) gave {type(got).__name__}"
                if isinstance(got, Call):
                    assert isinstance(got.message, str) and isinstance(got.target, str), (
                        f"{got!r}: target or message is no text"
                    )


@invariant(
    "SN-05", "An address of the view that the API was not given (by its peers or groups) is refused, not called."
)
def _target_selected(s: SendApiSubject) -> None:
    from mas.runtime.boundary.send_api import ONLY, SENDER, Call

    view = _views()[2]
    in_view = [*view.peers, *view.groups]
    for plugin in _plugins(s):
        offered = set(plugin.select(view).addresses)
        for address in (a for a in in_view if a not in offered):
            attempts: list[tuple[str, dict]] = []
            for tool in plugin.tools(view, None):
                props = (tool.get("parameters") or {}).get("properties") or {}
                if "to" in props:
                    attempts.append((tool["name"], {"to": address, "message": "m"}))
            names = [f"delegate_to_{address}", f"send_to_{address}"]
            for tool in plugin.tools(view, None):  # the same tool, named for the other address
                names += [tool["name"][: -len(a)] + address for a in offered if tool["name"].endswith(a)]
            for name in dict.fromkeys(names):
                if plugin.owns(name):
                    attempts.append((name, {"task": "t", "message": "m"}))
            for name, args in attempts:
                got = plugin.resolve(name, args)
                if isinstance(got, Call) and got.target not in {ONLY, SENDER, "", "user"}:
                    raise AssertionError(
                        f"with the parameters {dict(plugin.params)}, {name}({args}) made a call to {got.target!r}, "
                        f"which the API does not offer ({sorted(offered)})"
                    )


@invariant(
    "SN-06",
    "The model gets only the choices a tool declares: an undeclared intent, target or end flag changes nothing.",
)
def _no_invented_choice(s: SendApiSubject) -> None:
    from mas.runtime.boundary.delegation.policy import SEND_INTENTS
    from mas.runtime.boundary.send_api import Call

    for plugin, view, _manifest, tools in _grid(s):
        address = (view.addresses or ("a",))[0]
        for tool in tools:
            props = (tool.get("parameters") or {}).get("properties") or {}
            base = {"message": "m", "task": "t", **({"to": address} if "to" in props else {})}
            base = {k: v for k, v in base.items() if k in props}
            plain = plugin.resolve(tool["name"], base)
            if isinstance(plain, Call):
                assert plain.intent in SEND_INTENTS, f"{tool['name']}: intent {plain.intent!r} is not a send intent"
            for extra in (
                {"intent": "publish"},
                {"intent": "steer"},
                {"end": True},
                {"target": "intruder"},
                {"ends": True},
            ):
                undeclared = {k: v for k, v in extra.items() if k not in props}
                if not undeclared:
                    continue
                got = plugin.resolve(tool["name"], {**base, **undeclared})
                if isinstance(plain, Call) and isinstance(got, Call):
                    assert got == plain, (
                        f"{tool['name']}: the undeclared {undeclared} changed the call {plain} to {got}"
                    )
                if isinstance(got, Call) and isinstance(plain, str):
                    raise AssertionError(
                        f"{tool['name']}: an undeclared {undeclared} turned a refusal into the call {got}"
                    )


@invariant(
    "SN-07", "It offers only addresses it selects: a restricted API does not list a peer or a group it was not given."
)
def _offers_selected(s: SendApiSubject) -> None:
    view = _views()[2]
    for plugin in _plugins(s):
        shown = plugin.select(view)
        assert set(shown.peers) <= set(view.peers) | set(view.others), "select() added a peer the view does not have"
        assert set(shown.groups) <= set(view.groups) | set(view.generated), (
            "select() added a group the view does not have"
        )
        assert plugin.select(shown) == shown, "select() is not idempotent"
        text = json.dumps(plugin.tools(view, None))
        for hidden in set(view.peers) | set(view.groups) | set(view.others) | set(view.generated):
            if hidden not in shown.addresses and hidden in {"alpha", "beta", "team", "gen-1", "hidden-agent"}:
                assert f'"{hidden}"' not in text and f"_{hidden}" not in text, (
                    f"it offers {hidden!r}, which it does not select"
                )


@invariant(
    "SN-08",
    "A tool that reads the view shows the addresses the API selects and no others; a send tool answers nothing.",
)
def _answer(s: SendApiSubject) -> None:
    view = _views()[2]
    for plugin in _plugins(s):
        shown = set(plugin.select(view).addresses)
        for tool in plugin.tools(view, None):
            for args in ({}, {"match": "*"}, {"match": "hidden*"}, {"match": "[x"}, {"match": 5}):
                try:
                    got = plugin.answer(tool["name"], args, view)
                except Exception as exc:
                    raise AssertionError(f"answer({tool['name']}, {args}) raised {type(exc).__name__}: {exc}") from exc
                if got is None:
                    continue
                assert isinstance(got, str), f"answer({tool['name']}) is a {type(got).__name__}"
                for name in ("hidden-agent", "gen-1", "alpha", "beta", "é-3", "team"):
                    if name not in shown:
                        assert name not in got, f"answer({tool['name']}, {args}) shows {name!r}, which is not offered"


@invariant(
    "SN-09", "A parameter it does not read, or one of the wrong kind, is refused with SendApiError, not ignored."
)
def _params(s: SendApiSubject) -> None:
    from mas.runtime.boundary.send_api import SendApiError

    for params in ({"__nope__": 1}, {"peers": "alpha"}, {"peers": 5}, {"groups": 7}, {"groups": "everything"}):
        try:
            s.build(params)
        except SendApiError:
            continue
        except TypeError as exc:
            raise AssertionError("the plugin is not built from params") from exc
        except Exception as exc:
            raise AssertionError(f"{params} raised {type(exc).__name__}, not SendApiError: {exc}") from exc
        raise AssertionError(f"the parameters {params} were accepted")


@invariant("SN-10", "It is a function of its arguments: an API that has served many calls answers as a fresh one.")
def _no_hidden_state(s: SendApiSubject) -> None:
    used = s.make()
    view = _views()[2]
    for _ in range(3):
        for tool in used.tools(view, None):
            for args in _argument_sets(tool, "alpha"):
                used.resolve(tool["name"], args)
    fresh = s.make()
    assert used.tools(view, None) == fresh.tools(view, None), "a used API lists other tools than a fresh one"
    for tool in fresh.tools(view, None):
        for args in _argument_sets(tool, "alpha"):
            assert used.resolve(tool["name"], args) == fresh.resolve(tool["name"], args), (
                f"{tool['name']}({args!r:.80}) resolves differently once the API has been used"
            )


@invariant(
    "SN-11",
    "A delegation it resolves is one the host counts, so the ceilings of the turn end hold: past max_delegations "
    "answers left open, or past max_depth, the send is refused with a reason and changes nothing.",
)
def _delegation_ceiling(s: SendApiSubject) -> None:
    from contextlib import ExitStack

    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost, sender_waits
    from mas.library.standard.plugins.turn_end.default import DefaultCall
    from mas.runtime.boundary.agentcomm.protocol import AgentCommError, bound_depth
    from mas.runtime.boundary.send_api import Call

    counted = {"", "task", "ask"}  # the intents of a send whose caller waits for the answer: a delegation
    view = _views()[2]
    seen: list[Call] = []
    for plugin in _plugins(s):
        for tool in plugin.tools(view, None):
            props = (tool.get("parameters") or {}).get("properties") or {}
            address = (view.addresses or ("a",))[0]
            base = {k: v for k, v in {"message": "m", "task": "t", "to": address}.items() if k in props}
            for declared in ("task", "ask"):  # the model asks for a delegation by name
                if "intent" in props:
                    got = plugin.resolve(tool["name"], {**base, "intent": declared})
                    if isinstance(got, Call):
                        assert got.intent == declared, (
                            f"{tool['name']}: a {declared} became the intent {got.intent!r}, which the host does "
                            "not count as a delegation, so the ceilings do not see it"
                        )
            got = plugin.resolve(tool["name"], base)
            if isinstance(got, Call) and tool["name"].startswith(("delegate", "ask")):  # named for a delegation
                assert got.intent in counted, f"{tool['name']} sends the intent {got.intent!r}, not a delegation"
            if isinstance(got, Call) and got.intent in counted:
                seen.append(got)
    assert seen, "it declares that it delegates (delegation.send_wait) and offers no tool whose send is a delegation"

    for limit in (0, 1, 2, 3):
        host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s"})
        host.set_turn_end("a", DefaultCall(max_delegations=limit, max_depth=2))
        try:
            with ExitStack() as open_:
                for _ in range(limit):
                    open_.enter_context(sender_waits(host, "a", "s", seen[0].intent))
                for _ in range(2):  # past the ceiling, each refused, each leaving the count where it was
                    try:
                        with sender_waits(host, "a", "s", seen[0].intent):
                            raise AssertionError(f"delegation {limit + 1} went through a ceiling of {limit}")
                    except AgentCommError as exc:
                        assert str(exc).strip(), "the refusal says nothing why"
                open_.close()
                if limit:
                    with sender_waits(host, "a", "s", seen[0].intent):  # all answered: room again
                        pass
        finally:
            host.close()
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s"})
    host.set_turn_end("a", DefaultCall(max_depth=2))
    try:
        for depth, allowed in ((0, True), (1, True), (2, False), (5, False)):
            with bound_depth(depth):
                try:
                    with sender_waits(host, "a", "s", seen[0].intent):
                        pass
                except AgentCommError as exc:
                    assert not allowed and str(exc).strip(), f"a delegation at depth {depth} was refused: {exc}"
                else:
                    assert allowed, f"a delegation at depth {depth} went through a ceiling of 2"
    finally:
        host.close()


class _Wire:
    """A link that records what reaches it, and carries every intent."""

    USES = frozenset({"delegation.send", "delegation.send_wait", "delegation.sender", "delegation.headers"})
    HONOURED_SEND_INTENTS = frozenset({"task", "ask", "inform", "publish"})

    def __init__(self) -> None:
        self.got: list[str] = []

    async def asend(self, target: str, message: str, **_kw: Any) -> str:
        self.got.append(f"{target}:{message}")
        return "ok"


class _GroupCtx:
    """The context of an agent whose spec has one group of two peers."""

    agent_id = "x"
    routes: dict = {}  # noqa: RUF012
    comm = None
    peer_descriptions: dict = {}  # noqa: RUF012
    manifest = {  # noqa: RUF012
        "spec": {"communication": {"peers": [{"id": "a"}, {"id": "b"}], "groups": {"team": ["a", "b"]}}}
    }


def _group_needs_declaring(host: Any) -> None:
    """A send a plugin's call makes to a group is fanned out to its members only when the plugin declared
    ``delegation.group``: without it the host refuses the send, and no member is reached."""
    import asyncio

    from mas.runtime.boundary.apis import build_api

    for uses, reached in (
        (frozenset({"delegation.send"}), False),
        (frozenset({"delegation.send", "delegation.group"}), True),
    ):
        wire = _Wire()
        tool = type(host)(comm=wire)
        api = build_api("send_api", "kit", uses, tool.delegation_doors())
        got = asyncio.run(tool.asend("team", "m", intent="inform", via=api, ctx=_GroupCtx()))
        assert bool(wire.got) == reached, (
            f"a send to a group by a plugin declaring {sorted(uses)} reached {wire.got}: {got!r}"
        )
        if not reached:
            assert "may not use 'delegation.group'" in str(got), f"the refusal says {got!r}"


@invariant(
    "SN-12",
    "A delegation API the plugin did not declare (send, send_wait, answer, group) is refused by the send tool with a "
    "typed error and one trace event, and nothing is sent; what a plugin does declare goes through.",
)
def _undeclared_delegation_refused(s: SendApiSubject) -> None:
    import asyncio
    from unittest import mock

    from mas.library.standard.lib.comm.delegation_api import WAITING_INTENTS
    from mas.library.standard.plugins.system_tools.send import SendTool
    from mas.runtime.boundary import apis
    from mas.runtime.boundary.apis import declared_uses
    from mas.runtime.boundary.send_api import Call

    cls = type(s.make())
    wire = _Wire()
    host = SendTool(comm=wire, allowed_peers=("a", "b"))
    for declared_set in (declared_uses(cls, "send_api"), frozenset()):
        bad = probe_undeclared(
            "send_api",
            cls.__name__,
            declared_set,
            host.delegation_doors(),
            args={
                "delegation.send": (("a", "hi"), {"intent": "inform"}),
                "delegation.send_wait": (("a", "do"), {"intent": "task"}),
                "delegation.answer": (("text",), {}),
                "delegation.group": (("team",), {}),
            },
            probe=lambda: tuple(wire.got),
        )
        assert not bad, "; ".join(bad)

    _group_needs_declaring(host)
    view = _views()[1]
    reached = 0
    for plugin in _plugins(s):
        tools = plugin.tools(view, None)
        flipped = object.__new__(type("Undeclared", (type(plugin),), {"USES": frozenset()}))
        flipped.__dict__.update(plugin.__dict__)  # the same plugin, now declaring nothing
        for tool in tools:
            props = (tool.get("parameters") or {}).get("properties") or {}
            args = {k: v for k, v in {"message": "m", "task": "t", "to": "a"}.items() if k in props}
            answered = plugin.answer(tool["name"], args, view)
            got = plugin.resolve(tool["name"], args)
            if answered is None and not isinstance(got, Call):
                continue
            need = (
                "delegation.answer"
                if answered is not None
                else "delegation.send_wait"
                if got.intent in WAITING_INTENTS
                else "delegation.send"
            )
            events: list[dict[str, Any]] = []
            with mock.patch.object(apis, "_emit", events.append):
                host = SendTool(comm=(wire := _Wire()), allowed_peers=("a", "b"), apis=[flipped])
                text = asyncio.run(host.acall_delegate_tool(tool["name"], args))
            if "may not use" not in str(text):
                continue  # refused before it reached the door (an address to choose, a peer to name): nothing to judge
            reached += 1
            assert [e.get("api") for e in events] == [need], f"{tool['name']}: the host traced {events}, not {need}"
            assert not wire.got, f"{tool['name']}: {need} was not declared and the message was sent"
            events.clear()
            with mock.patch.object(apis, "_emit", events.append):
                host = SendTool(comm=(wire := _Wire()), allowed_peers=("a", "b"), apis=[plugin])
                text = asyncio.run(host.acall_delegate_tool(tool["name"], args))
            assert "may not use" not in str(text), f"{tool['name']} needs {need}, which it does not declare: {text}"
    assert reached, "no tool of the plugin reached the host's door: nothing was judged"


def declared(subject: SendApiSubject) -> set[str]:
    """The optional features the plugin class declares: ``delegates`` (it declares ``delegation.send_wait``)."""
    from mas.runtime.boundary.apis import declared_uses

    return {"delegates"} if "delegation.send_wait" in declared_uses(type(subject.make()), "send_api") else set()


def run_invariants(subject: SendApiSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("send_api", declared(subject)))


class SendApiConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> SendApiSubject:
        return SendApiSubject(self.make_plugin, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("send_api", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
