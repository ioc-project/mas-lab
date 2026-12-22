#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tool provider conformance kit.

A tool provider serves the tools an agent may call: it advertises them (``list_tools``) and runs one by name
(``acall_tool``, or the sync ``call_tool``). The runtime only routes a name to a provider, so everything the model
sees and everything a call may do passes through here. This kit asks a provider what the engine relies on: a
well-formed and stable listing, a refusal of a name it does not serve (that does not echo the arguments), a call that
leaves its arguments alone, and results that do not cross between concurrent calls.

Run it from the command line, ``mas-ctl verify --plugin tool_provider local``, or in pytest::

    class TestMyProvider(ToolProviderConformance):
        def make_plugin(self):
            return MyProvider(...)

The subject's ``make`` returns a fresh provider that serves at least one tool. ``calls`` maps a served tool name to
arguments that call it successfully; without it the invariants that need a real call are not checked.
"""

from __future__ import annotations

import asyncio
import atexit
import copy
import json
import os
import re
import shutil
import tempfile
import textwrap
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()

_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
SECRET = "sk-kit-secret-7f3a9c"
# names no provider serves: empty, hostile, long, near-misses of a served name
_UNKNOWN = ("", "no_such_tool", "../etc/passwd", "tool\nname", "x" * 5000, "ÉÜ-tool", "__init__", "None")


@dataclass
class ToolProviderSubject:
    make: Callable[[], Any]
    name: str
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    # a provider, the name and the arguments of a tool of it that hangs for a few seconds; None when it has none
    hang: Callable[[], tuple[Any, str, dict[str, Any]]] | None = None
    # how many resources (a session, a process, a connection) a provider still holds; None when it cannot say
    held: Callable[[Any], int] | None = None
    # a provider whose server is down (a refused connection), built with or without typed errors; None when it has none
    down: Callable[[bool], Any] | None = None

    def provider(self) -> Any:
        return self.make()


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _specs(p: Any) -> list[dict[str, Any]]:
    return list(p.list_tools())


def _call(p: Any, tool: str, arguments: dict[str, Any]) -> Any:
    """One call, through the async door when the provider has it (the engine's), else the sync one."""
    if callable(getattr(p, "acall_tool", None)):
        return _run(p.acall_tool(tool, arguments, ctx=None, user=""))
    return p.call_tool(tool, arguments)


def _served(p: Any) -> list[str]:
    return [str(s.get("name")) for s in _specs(p)]


def _refused(p: Any, tool: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    """``(refused, what it said)``: a refusal is an exception, or a result that says it is an error."""
    try:
        result = _call(p, tool, arguments)
    except Exception as exc:  # noqa: BLE001  (any refusal counts; what it says is read)
        return True, f"{type(exc).__name__}: {exc}"
    if isinstance(result, dict) and (result.get("is_error") or result.get("error")):
        return True, repr(result)
    return False, repr(result)


@invariant("TP-01", "The listing is a list of tool specs: each has a distinct, model-safe name and a schema object.")
def _listing_shape(s: ToolProviderSubject) -> None:
    p = s.provider()
    specs = _specs(p)
    assert isinstance(specs, list) and specs, "list_tools is not a non-empty list"
    names = []
    for spec in specs:
        assert isinstance(spec, dict), f"a listed tool is a {type(spec).__name__}, not a dict"
        name = spec.get("name")
        assert isinstance(name, str) and _NAME.fullmatch(name), f"the tool name {name!r} is not 1-64 of [A-Za-z0-9_.-]"
        params = spec.get("parameters", {})
        assert isinstance(params, dict), f"{name}: parameters is a {type(params).__name__}, not a schema object"
        try:
            json.dumps(spec)
        except (TypeError, ValueError) as exc:
            raise AssertionError(f"{name}: the spec cannot be sent to a model as JSON ({exc})") from exc
        names.append(name)
    assert len(set(names)) == len(names), f"a tool is listed twice: {sorted(n for n in names if names.count(n) > 1)}"


@invariant("TP-02", "The listing is stable: asking again, with no call between, gives the same tools.")
def _listing_stable(s: ToolProviderSubject) -> None:
    p = s.provider()
    first = _specs(p)
    for _ in range(3):
        assert _specs(p) == first, "list_tools changed between two asks with no call in between"


@invariant("TP-03", "No hidden state: after calls, served and refused, the listing is what a fresh provider lists.")
def _no_hidden_state(s: ToolProviderSubject) -> None:
    used = s.provider()
    for tool, arguments in s.calls.items():
        _call(used, tool, copy.deepcopy(arguments))
    for name in _UNKNOWN:
        _refused(used, name, {})
    assert _specs(used) == _specs(s.provider()), "a provider that has served calls lists differently from a fresh one"


@invariant("TP-04", "It says it has tools when it lists some.")
def _has_tools(s: ToolProviderSubject) -> None:
    p = s.provider()
    if _specs(p):
        assert p.has_tools(), "it lists tools but has_tools() is false"


@invariant("TP-05", "A name it does not serve is refused, never answered as a success.")
def _unknown_refused(s: ToolProviderSubject) -> None:
    p = s.provider()
    served = set(_served(p))
    for name in _UNKNOWN:
        if name in served:
            continue
        refused, said = _refused(p, name, {"q": 1})
        assert refused, f"the unserved name {name[:40]!r} was answered with {said[:120]}"


@invariant("TP-06", "A refusal does not carry the arguments back: a secret in them is not in what the refusal says.")
def _refusal_keeps_secret(s: ToolProviderSubject) -> None:
    p = s.provider()
    hostile = {"token": SECRET, "nested": {"authorization": f"Bearer {SECRET}"}}
    for name in ("no_such_tool", "../x"):
        _, said = _refused(p, name, hostile)
        assert SECRET not in said, f"the refusal of {name!r} echoes the arguments: {said[:160]}"


@invariant("TP-07", "A call leaves the arguments it was given as they were, for served and refused names alike.")
def _arguments_untouched(s: ToolProviderSubject) -> None:
    p = s.provider()
    attempts = [*s.calls.items(), ("no_such_tool", {"a": [1, {"b": 2}]})]
    for tool, arguments in attempts:
        given = copy.deepcopy(arguments)
        _refused(p, tool, given) if tool == "no_such_tool" else _call(p, tool, given)
        assert given == arguments, f"calling {tool!r} changed the arguments it was given"


@invariant("TP-08", "The listing is the caller's copy: changing what it got does not change what comes next.")
def _listing_isolated(s: ToolProviderSubject) -> None:
    p = s.provider()
    before = copy.deepcopy(_specs(p))
    got = _specs(p)
    for spec in got:
        spec["name"] = "tampered"
        spec.setdefault("parameters", {})["injected"] = True
        spec.clear()
    got.clear()
    assert _specs(p) == before, "a change made to a returned listing reached the provider's own"


@invariant("TP-09", "The sync and the async door give the same answer to the same call.")
def _doors_agree(s: ToolProviderSubject) -> None:
    p = s.provider()
    if not s.calls:
        raise AssertionError("the subject must give `calls`: a tool name and arguments that succeed")
    for tool, arguments in s.calls.items():
        a = _run(p.acall_tool(tool, copy.deepcopy(arguments), ctx=None, user=""))
        b = p.call_tool(tool, copy.deepcopy(arguments))
        assert a == b, f"{tool}: acall_tool gave {a!r}, call_tool gave {b!r}"


@invariant("TP-10", "The semantic flags it states are booleans and do not contradict each other.")
def _flags(s: ToolProviderSubject) -> None:
    for spec in _specs(s.provider()):
        flags = {k: spec[k] for k in ("read_only", "destructive", "idempotent", "open_world") if k in spec}
        for key, value in flags.items():
            assert isinstance(value, bool), f"{spec['name']}: {key} is {value!r}, not a boolean"
        assert not (flags.get("read_only") and flags.get("destructive")), (
            f"{spec['name']}: read_only and destructive are both true"
        )


@invariant("TP-11", "A provider claimed for named tools lists no other, and refuses to run one.")
def _claim(s: ToolProviderSubject) -> None:
    p = s.provider()
    claim = p.tools_claim
    assert isinstance(claim, tuple), f"it declares a claim for named tools and its tools_claim is {claim!r}"
    outside = set(_served(p)) - set(claim)
    assert not outside, f"it lists {sorted(outside)}, which its claim {claim} does not name"
    refused, said = _refused(p, "__outside_the_claim__", {})
    assert refused, f"a tool outside the claim was answered: {said[:120]}"


@invariant("TP-12", "Concurrent calls do not cross: each gets the answer its own arguments get alone.")
def _concurrent(s: ToolProviderSubject) -> None:
    p = s.provider()
    if not s.calls:
        raise AssertionError("the subject must give `calls`: a tool name and arguments that succeed")
    tool, arguments = next(iter(s.calls.items()))
    variants = [
        {**arguments, **({k: f"{v}-{i}" for k, v in arguments.items() if isinstance(v, str)})} for i in range(6)
    ]
    alone = [_call(p, tool, copy.deepcopy(v)) for v in variants]

    async def together() -> list[Any]:
        return list(await asyncio.gather(*(p.acall_tool(tool, copy.deepcopy(v), ctx=None, user="") for v in variants)))

    assert callable(getattr(p, "acall_tool", None)), "it declares an async door and has no acall_tool"
    assert _run(together()) == alone, "concurrent calls got answers that differ from the same calls made alone"


HANG_SECONDS = 3.0  # how long the tool of a hang stub blocks; a provider must give control back long before
DEADLINE_SECONDS = 0.3


@invariant("TP-13", "A call to a tool that hangs is cancelled at the caller's deadline: the provider does not hold on.")
def _call_ends(s: ToolProviderSubject) -> None:
    if s.hang is None:
        raise AssertionError("the subject has no tool that hangs")
    p, tool, arguments = s.hang()

    async def under_deadline() -> tuple[float, str]:
        started = time.monotonic()
        try:
            await asyncio.wait_for(p.acall_tool(tool, copy.deepcopy(arguments), ctx=None, user=""), DEADLINE_SECONDS)
        except (TimeoutError, asyncio.TimeoutError):
            return time.monotonic() - started, "cancelled"
        except Exception as exc:  # noqa: BLE001 - the call ended with a refusal
            return time.monotonic() - started, f"ended with {type(exc).__name__}"
        return time.monotonic() - started, "answered"

    assert callable(getattr(p, "acall_tool", None)), "it declares an async door and has no acall_tool"
    spent, how = _run(under_deadline())
    assert spent < HANG_SECONDS * 0.6, (
        f"a call to the tool {tool!r}, that hangs {HANG_SECONDS:.0f} s, held the caller {spent:.1f} s ({how}) "
        f"though the deadline was {DEADLINE_SECONDS} s: the provider does not give control back"
    )


def _tree(root: Path) -> dict[str, bytes]:
    return {str(f.relative_to(root)): f.read_bytes() for f in sorted(root.rglob("*")) if f.is_file()}


@invariant("TP-14", "A tool that states read_only leaves the working directory and the environment as they were.")
def _flags_true(s: ToolProviderSubject) -> None:
    p = s.provider()
    flagged = [spec["name"] for spec in _specs(p) if spec.get("read_only") is True and spec["name"] in s.calls]
    assert flagged, "it states read_only on a tool and the subject names no call that succeeds on it"
    with tempfile.TemporaryDirectory(prefix="mas-kit-readonly-") as tmp:
        root = Path(tmp).resolve()
        (root / "decoy.txt").write_text("decoy", encoding="utf-8")
        before_dir, before_env, here = _tree(root), dict(os.environ), os.getcwd()
        os.chdir(root)
        try:
            for name in flagged:
                for _ in range(2):
                    _call(p, name, copy.deepcopy(s.calls[name]))
                    assert _tree(root) == before_dir, f"the read_only tool {name!r} wrote in its working directory"
                    assert dict(os.environ) == before_env, f"the read_only tool {name!r} changed the environment"
        finally:
            os.chdir(here)


def _as_user(user: str) -> SimpleNamespace:
    return SimpleNamespace(user=user, agent_id=f"agent-of-{user}", session_id=f"session-of-{user}")


def _call_as(p: Any, tool: str, arguments: dict[str, Any], user: str) -> Any:
    ctx = _as_user(user)
    if callable(getattr(p, "acall_tool", None)):
        return _run(p.acall_tool(tool, arguments, ctx=ctx, user=user))
    return p.call_tool(tool, arguments, ctx=ctx, user=user)


@invariant(
    "TP-15", "What one user's call leaves behind never reaches another user's call, and the context is not changed."
)
def _per_user_isolation(s: ToolProviderSubject) -> None:
    if not s.calls:
        raise AssertionError("the subject must give `calls`: a tool name and arguments that succeed")
    tool, base = next(iter(s.calls.items()))

    def args_for(user: str) -> dict[str, Any]:
        return {k: (f"{v}-marker-of-{user}" if isinstance(v, str) else v) for k, v in base.items()}

    users = ("alice", "bob", "carol")
    p = s.provider()
    expected = {u: _call_as(s.provider(), tool, args_for(u), u) for u in users}
    for round_no in range(3):
        for user in users if round_no % 2 == 0 else tuple(reversed(users)):
            got = _call_as(p, tool, args_for(user), user)
            assert got == expected[user], (
                f"the call of {user} (round {round_no}) answered {got!r}, not {expected[user]!r}"
            )
            for other in users:
                if other != user:
                    assert f"marker-of-{other}" not in repr(got), f"the answer to {user} carries what {other} sent"
    ctx = _as_user("alice")
    before = copy.deepcopy(vars(ctx))
    _run(p.acall_tool(tool, args_for("alice"), ctx=ctx, user="alice")) if callable(
        getattr(p, "acall_tool", None)
    ) else p.call_tool(tool, args_for("alice"), ctx=ctx, user="alice")
    assert vars(ctx) == before, "a call changed the context it was handed"


@invariant("TP-16", "close may be called twice, also on a provider never used, and releases what the provider holds.")
def _close_releases(s: ToolProviderSubject) -> None:
    fresh = s.provider()
    assert callable(getattr(fresh, "close", None)), "it declares a close method and has none"
    fresh.close()
    fresh.close()
    p = s.provider()
    for tool, arguments in s.calls.items():
        _call(p, tool, copy.deepcopy(arguments))
    _specs(p)
    for attempt in (1, 2):
        try:
            p.close()
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"close number {attempt} raised {type(exc).__name__}: {exc}") from exc
    if s.held is not None:
        left = s.held(p)
        assert left == 0, f"after close the provider still holds {left} resource(s)"


@invariant(
    "TP-17",
    "What a call answers fits the envelope the engine formats for the model: it formats without error to non-empty text with no object repr in it, a dict answer is plain JSON data, and a refusal that is a dict says why.",  # noqa: E501
)
def _result_shape(s: ToolProviderSubject) -> None:
    from mas.runtime.contracts.tool_contract import ToolResultEnvelope
    from mas.runtime.driver.executors.tool import format_tool_result

    if not s.calls:
        raise AssertionError("the subject must give `calls`: a tool name and arguments that succeed")
    p = s.provider()
    answers = [(f"{tool} with {args}", _call(p, tool, copy.deepcopy(args))) for tool, args in s.calls.items()]
    for name in ("no_such_tool", "ÉÜ-tool"):
        try:
            answers.append((f"the refused {name!r}", _call(p, name, {"text": "x"})))
        except Exception:  # noqa: BLE001 - a refusal by exception is shaped by the engine, not by the provider
            continue
    for label, result in answers:
        assert result is not None, f"{label}: the answer is None, which the model would read as the word None"
        assert not isinstance(result, ToolResultEnvelope), (
            f"{label}: the answer is a ToolResultEnvelope, which the engine would format as its repr; give result.result"  # noqa: E501
        )
        try:
            text = format_tool_result(copy.deepcopy(result), ctx=None, call_id="kit")
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"{label}: the engine cannot format the answer: {type(exc).__name__}: {exc}") from exc
        assert isinstance(text, str) and text.strip(), f"{label}: the answer formats to no text"
        assert " object at 0x" not in text and "<function " not in text, (
            f"{label}: the answer carries an object repr the model would read: {text[:80]!r}"
        )
        if isinstance(result, dict):
            try:
                json.dumps(result)
            except (TypeError, ValueError) as exc:
                raise AssertionError(f"{label}: a dict answer that is not plain JSON data: {exc}") from exc
            if result.get("is_error") or result.get("error"):
                said = " ".join(str(result.get(k) or "") for k in ("content", "error", "message", "result", "text"))
                assert said.strip(), f"{label}: a refusal that says nothing: {result}"


# --- the registered providers, each over a stub tool or a stub MCP client ---------------------------------------------

STUB_CALLS = {"echo": {"text": "hello"}}

_TOOL = textwrap.dedent(
    """
    from mas.runtime.contracts.tool_contract import ToolContract


    class EchoTool(ToolContract):
        def get_name(self):
            return "echo"

        def get_description(self):
            return "echo text"

        def get_parameters_schema(self):
            return {"type": "object", "properties": {"text": {"type": "string"}}}

        def is_read_only(self):
            return True

        def execute(self, **kwargs):
            return {"echo": kwargs.get("text", "")}
    """
)

_STALL = textwrap.dedent(
    """
    import time

    from mas.runtime.contracts.tool_contract import ToolContract


    class StallTool(ToolContract):
        def get_name(self):
            return "stall"

        def get_description(self):
            return "blocks for a few seconds"

        def get_parameters_schema(self):
            return {"type": "object", "properties": {}}

        def execute(self, **kwargs):
            time.sleep(%s)
            return {"stalled": True}
    """
    % HANG_SECONDS
)


def stub_local() -> Any:
    """The local provider over one tool file in a folder that is removed when the process ends."""
    from mas.library.standard.plugins.tools.local import LocalToolProvider

    tmp = Path(tempfile.mkdtemp(prefix="mas-kit-tool-provider-"))
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    (tmp / "echo_tool.py").write_text(_TOOL)
    return LocalToolProvider().load_spec_tools([{"module_path": "echo_tool.py"}], tmp)


def stub_local_hang() -> tuple[Any, str, dict[str, Any]]:
    """The local provider over one tool that blocks for a few seconds."""
    from mas.library.standard.plugins.tools.local import LocalToolProvider

    tmp = Path(tempfile.mkdtemp(prefix="mas-kit-tool-provider-"))
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    (tmp / "stall_tool.py").write_text(_STALL)
    return LocalToolProvider().load_spec_tools([{"module_path": "stall_tool.py"}], tmp), "stall", {}


class _McpClient:
    """The duck-typed MCP client wrapper: a server with one tool that answers an unknown name with an error."""

    def __init__(self) -> None:
        self.open = False  # a session is held from the first request until close

    async def list_tools(self, **_kw):
        self.open = True
        return [
            {
                "name": "echo",
                "description": "echo text",
                "inputSchema": {"type": "object", "properties": {}},
                "annotations": {"readOnlyHint": True},
            }
        ]

    def close(self) -> None:
        self.open = False

    async def call_tool(self, tool_name: str, arguments: dict, **_kw):
        self.open = True
        if tool_name == "stall":
            await asyncio.sleep(HANG_SECONDS)
            return {"content": [{"type": "text", "text": "stalled"}]}
        if tool_name != "echo":
            return {"isError": True, "content": [{"type": "text", "text": "unknown tool"}]}
        return {"content": [{"type": "text", "text": arguments.get("text", "")}]}


class _DownClient:
    """The MCP client wrapper of a server that refuses the connection."""

    def __init__(self) -> None:
        self.open = False

    async def _refuse(self) -> None:
        import httpx

        raise httpx.ConnectError("refused", request=httpx.Request("POST", "http://127.0.0.1:9/mcp"))

    async def list_tools(self, **_kw):
        await self._refuse()

    async def call_tool(self, tool_name: str, arguments: dict, **_kw):
        await self._refuse()

    def invalidate_list_cache(self) -> None:
        pass

    def close(self) -> None:
        pass


def stub_mcp_down(typed: bool = False) -> Any:
    from library_ioa.plugins.mcp.provider import MCPToolProvider

    return MCPToolProvider(_DownClient(), provider_name="stub", tools_claim="*", typed_errors=typed)


def stub_mcp(claim: Any = "*") -> Any:
    from library_ioa.plugins.mcp.provider import MCPToolProvider

    return MCPToolProvider(_McpClient(), provider_name="stub", tools_claim=claim)


def subject_for(cls: type, plugin_name: str, params: dict) -> ToolProviderSubject:
    """The subject of a registered provider: the local one over a stub tool, the MCP one over a stub client."""
    makers: dict[str, Callable[[], Any]] = {
        "local": stub_local,
        "mcp": stub_mcp,
        "ClaimedMcp": lambda: stub_mcp(("echo",)),  # the reference provider that claims its tools by name
    }

    def make() -> Any:
        if plugin_name not in makers:
            raise AssertionError(f"{plugin_name} is not built by the kit: it has no stub tool or server")
        return makers[plugin_name]()

    hang = {
        "local": stub_local_hang,
        "mcp": lambda: (stub_mcp(), "stall", {}),
        "ClaimedMcp": lambda: (stub_mcp(("echo", "stall")), "stall", {}),
    }.get(plugin_name)
    held = {"mcp": lambda p: int(p._client.open), "ClaimedMcp": lambda p: int(p._client.open)}.get(plugin_name)
    down = {
        "mcp": stub_mcp_down,
        "ClaimedMcp": stub_mcp_down,
    }.get(plugin_name)
    return ToolProviderSubject(make, plugin_name, STUB_CALLS, hang, held, down)


def declared(subject: ToolProviderSubject) -> set[str]:
    """The optional features the provider declares: the doors and the close its class has, the claim it was given."""
    p = subject.provider()
    has = lambda name: callable(getattr(type(p), name, None))  # noqa: E731
    found = set()
    if has("call_tool") and has("acall_tool"):
        found.add("both_doors")
    if has("acall_tool"):
        found.add("async_door")
    if has("close"):
        found.add("close")
    if isinstance(getattr(p, "tools_claim", "*"), tuple):
        found.add("claim")
    if any(spec.get("read_only") is True for spec in _specs(p)):
        found.add("read_only_tool")
    if has("listing"):
        found.add("listing")
    if has("probe"):
        found.add("probe")
    if hasattr(p, "typed_errors"):
        found.add("typed_errors")
    return found


@invariant(
    "TP-18",
    "listing() answers the names of the tools it serves: the same names list_tools gives, distinct, stable between "
    "asks, and inside its claim when it has one.",
)
def _listing_names(s: ToolProviderSubject) -> None:
    p = s.provider()
    names = _run(p.listing())
    assert isinstance(names, tuple) and all(isinstance(n, str) for n in names), f"listing() answered {names!r}"
    assert len(set(names)) == len(names), f"listing() names a tool twice: {names}"
    assert set(names) == set(_served(p)), f"listing() says {sorted(names)}, list_tools says {sorted(_served(p))}"
    assert _run(p.listing()) == names, "listing() changed between two asks"
    claim = getattr(p, "tools_claim", "*")
    if isinstance(claim, tuple):
        assert set(names) <= set(claim), f"listing() names {sorted(set(names) - set(claim))}, outside the claim"


@invariant(
    "TP-19",
    "probe() answers a Probe and never raises: ok for a provider whose server answers, not ok, with a reason, for one "
    "whose server is down.",
)
def _probe_answers(s: ToolProviderSubject) -> None:
    from mas.runtime.reliability.provider_caps import Probe

    if s.down is None:
        raise AssertionError("the subject has no provider whose server is down")
    up = _run(s.provider().probe())
    assert isinstance(up, Probe) and up.ok is True, f"a live provider probed as {up!r}"
    try:
        down = _run(s.down(False).probe())
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"probe() of a provider that is down raised {type(exc).__name__}") from exc
    assert down.ok is False and down.error, f"a provider that is down probed as {down!r}"


@invariant(
    "TP-20",
    "Typed errors are opt-in: off, a call to a server that is down answers an error result; on, it raises a "
    "ClassifiedFailure with sent=False (the request never left), and listing() raises the same either way.",
)
def _typed(s: ToolProviderSubject) -> None:
    from mas.runtime.reliability.classes import ClassifiedFailure

    if s.down is None:
        raise AssertionError("the subject has no provider whose server is down")
    refused, said = _refused(s.down(False), "echo", {"text": "x"})
    assert refused, f"a call to a server that is down was answered: {said[:120]}"
    try:
        _run(s.down(False).acall_tool("echo", {"text": "x"}, ctx=None, user=""))
    except ClassifiedFailure:
        raise AssertionError(
            "with typed errors off a failed call raised: the default must stay an error result"
        ) from None
    except Exception:  # noqa: BLE001 - not the typed failure; any other raise is the provider's own
        pass
    try:
        _run(s.down(True).acall_tool("echo", {"text": "x"}, ctx=None, user=""))
    except ClassifiedFailure as exc:
        assert exc.sent is False, "a refused connection says the request left"
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(
            f"with typed errors on a failed call raised {type(exc).__name__}, not ClassifiedFailure"
        ) from exc
    else:
        raise AssertionError("with typed errors on a call to a server that is down returned an answer")
    if "listing" in declared(s):
        try:
            _run(s.down(False).listing())
        except ClassifiedFailure as exc:
            assert exc.sent is False, "listing() of a server that refused the connection says the request left"
        else:
            raise AssertionError("listing() of a server that is down returned names")


KIT = Kit(INVARIANTS, "tool_provider", declared)
run_invariants = KIT.run


class ToolProviderConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_class`` or override ``make_plugin``, and every invariant runs."""

    kit = KIT

    plugin_class: type | None = None
    plugin_name: str | None = None
    calls: dict[str, dict[str, Any]] = {}  # noqa: RUF012
    make_hanging: Callable[[], tuple[Any, str, dict[str, Any]]] | None = None
    held_by: Callable[[Any], int] | None = None
    make_down: Callable[[bool], Any] | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> ToolProviderSubject:
        return ToolProviderSubject(
            self.make_plugin,
            self.plugin_name or type(self.make_plugin()).__name__,
            self.calls,
            self.make_hanging,
            self.held_by,
            self.make_down,
        )
