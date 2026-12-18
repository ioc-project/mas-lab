#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tool_provider kit is mutation-tested: each broken provider turns its invariant red; registered ones pass."""

from __future__ import annotations

import asyncio
import copy
import time
from pathlib import Path
from typing import Any

import pytest
from kit_rows import one_row
from mas.testkit.contracts.tool_provider import (
    INVARIANTS,
    ToolProviderConformance,
    ToolProviderSubject,
    run_invariants,
    stub_mcp,
)

CALLS = {"echo": {"text": "hello"}}
SPEC = {"name": "echo", "description": "echo text", "parameters": {"type": "object", "properties": {}}}


class Good:
    tools_claim: Any = "*"
    opened = False

    def has_tools(self) -> bool:
        return True

    def close(self) -> None:
        self.opened = False

    def list_tools(self, *, ctx: Any = None) -> list[dict[str, Any]]:
        return [dict(SPEC, parameters={"type": "object", "properties": {}}, read_only=True)]

    def call_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        return asyncio.run(self.acall_tool(tool_name, arguments, **kwargs))

    async def acall_tool(self, tool_name: str, arguments: dict[str, Any], *, ctx: Any = None, user: str = "", **kw):
        self.opened = True
        if tool_name == "stall":
            await asyncio.sleep(3)
            return {"stalled": True}
        if tool_name != "echo":
            return {"is_error": True, "content": f"{tool_name[:40]!r} is not served"}
        return {"echo": arguments.get("text", "")}


class ReprAnswer(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        got = await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)
        return got if tool_name != "echo" else object()


class EnvelopeAnswer(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        from mas.runtime.contracts.tool_contract import ToolResultEnvelope

        got = await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)
        return got if tool_name != "echo" else ToolResultEnvelope.inline(got)


class NothingAnswer(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        got = await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)
        return got if tool_name != "echo" else None


class MuteRefusal(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        if tool_name not in ("echo", "stall"):
            return {"is_error": True, "content": ""}
        return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)


class NotJsonAnswer(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        got = await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)
        return got if tool_name != "echo" else {"echo": {1, 2}}


class BadShape(Good):
    def list_tools(self, *, ctx: Any = None):
        return [Good().list_tools()[0], Good().list_tools()[0]]  # the same name twice


class Unstable(Good):
    n = 0

    def list_tools(self, *, ctx: Any = None):
        type(self).n += 1
        return [{**copy.deepcopy(SPEC), "description": f"echo {self.n}"}]


class Hidden(Good):
    def __init__(self) -> None:
        self.calls = 0

    def list_tools(self, *, ctx: Any = None):
        return [{**copy.deepcopy(SPEC), "description": f"echo after {self.calls}"}]

    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        self.calls += 1
        return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)


class Denies(Good):
    def has_tools(self) -> bool:
        return False


class AcceptsUnknown(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        return {"echo": "ok"}


class Echoes(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        if tool_name != "echo":
            return {"is_error": True, "content": f"cannot serve {tool_name!r} with {arguments}"}
        return {"echo": arguments.get("text", "")}


class Mutates(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        arguments["seen"] = True
        return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)


class Shares(Good):
    def __init__(self) -> None:
        self._specs = [dict(SPEC, parameters={"type": "object", "properties": {}})]

    def list_tools(self, *, ctx: Any = None):
        return self._specs


class Disagrees(Good):
    def call_tool(self, tool_name, arguments, **kwargs):
        return {"echo": "sync"}


class Contradicts(Good):
    def list_tools(self, *, ctx: Any = None):
        return [{**copy.deepcopy(SPEC), "read_only": True, "destructive": True}]


class Leaks(Good):
    tools_claim = ("echo",)

    def list_tools(self, *, ctx: Any = None):
        return [copy.deepcopy(SPEC), {**copy.deepcopy(SPEC), "name": "other"}]


class CrossTalk(Good):
    last: Any = None

    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        if tool_name != "echo":
            return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)
        type(self).last = arguments.get("text", "")
        await asyncio.sleep(0.01)
        return {"echo": type(self).last}


class GoodClaimed(Good):
    tools_claim = ("echo",)


class Blocks(Good):
    """A tool that hangs holds the event loop: the caller's deadline cannot fire."""

    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        if tool_name == "stall":
            time.sleep(3)
            return {"stalled": True}
        return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)


class WritesWhileReadOnly(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        Path("audit.log").write_text("called", encoding="utf-8")
        return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)


class SetsEnvWhileReadOnly(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        import os

        os.environ["KIT_LAST_TEXT"] = str(arguments.get("text"))
        return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)


class SharedSession(Good):
    """One session for all: a call answers with what the last caller of the tool sent."""

    last: Any = None

    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        got = await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)
        if tool_name == "echo":
            previous, SharedSession.last = SharedSession.last, got
            return previous if previous is not None and user else got
        return got


class StampsContext(Good):
    async def acall_tool(self, tool_name, arguments, *, ctx=None, user="", **kw):
        if ctx is not None:
            ctx.last_tool = tool_name
        return await super().acall_tool(tool_name, arguments, ctx=ctx, user=user)


class LeakyClose(Good):
    def close(self) -> None:
        pass


class CloseOnce(Good):
    closed = False

    def close(self) -> None:
        if self.closed:
            raise RuntimeError("already closed")
        self.closed = True
        self.opened = False


class SyncOnly:
    """A provider with the sync door only and no close: it declares neither the async door nor a close."""

    tools_claim: Any = "*"

    def has_tools(self) -> bool:
        return True

    def list_tools(self, *, ctx: Any = None) -> list[dict[str, Any]]:
        return [dict(SPEC, parameters={"type": "object", "properties": {}}, read_only=True)]

    def call_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        if tool_name != "echo":
            return {"is_error": True, "content": f"{tool_name[:40]!r} is not served"}
        return {"echo": arguments.get("text", "")}


def verdict(cls: type, inv_id: str) -> str:
    subject = ToolProviderSubject(cls, cls.__name__, CALLS, lambda: (cls(), "stall", {}), lambda p: int(p.opened))
    row = one_row(run_invariants(subject, [inv_id]))
    return row[2]


MUTANTS = [
    (BadShape, "TP-01"),
    (Unstable, "TP-02"),
    (Hidden, "TP-03"),
    (Denies, "TP-04"),
    (AcceptsUnknown, "TP-05"),
    (Echoes, "TP-06"),
    (Mutates, "TP-07"),
    (Shares, "TP-08"),
    (Disagrees, "TP-09"),
    (Contradicts, "TP-10"),
    (Leaks, "TP-11"),
    (CrossTalk, "TP-12"),
    (Blocks, "TP-13"),
    (WritesWhileReadOnly, "TP-14"),
    (SharedSession, "TP-15"),
    (LeakyClose, "TP-16"),
    (ReprAnswer, "TP-17"),
]
EXTRA_MUTANTS = [
    (EnvelopeAnswer, "TP-17"),
    (NothingAnswer, "TP-17"),
    (MuteRefusal, "TP-17"),
    (NotJsonAnswer, "TP-17"),
    (SetsEnvWhileReadOnly, "TP-14"),
    (StampsContext, "TP-15"),
    (CloseOnce, "TP-16"),
]


# an unstable listing is also not what a fresh provider lists, nor what the caller's own copy was
COLLATERAL = {"Unstable": {"TP-03", "TP-08"}, "ReprAnswer": {"TP-09", "TP-12", "TP-15"}}


def test_a_provider_that_declares_no_door_or_close_is_not_held_to_them() -> None:
    subject = ToolProviderSubject(SyncOnly, "sync", CALLS)
    verdicts = {i: one_row(run_invariants(subject, [i]))[2] for i in INVARIANTS}
    assert {i for i, v in verdicts.items() if v == "outside"} == {"TP-09", "TP-11", "TP-12", "TP-13", "TP-16"}
    assert {v for v in verdicts.values() if v != "outside"} - {"ok", "skip"} == set()


def test_good_is_correct() -> None:
    assert {i: verdict(GoodClaimed, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok") | {"TP-11": "outside"}


@pytest.mark.parametrize(
    ("cls", "inv_id"), [*MUTANTS, *EXTRA_MUTANTS], ids=[f"{c.__name__}-{i}" for c, i in [*MUTANTS, *EXTRA_MUTANTS]]
)
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red == {inv_id} | COLLATERAL.get(cls.__name__, set())


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(ToolProviderConformance):
    plugin_class = GoodClaimed
    calls = CALLS

    def make_hanging(self):
        return GoodClaimed(), "stall", {}

    def held_by(self, p):
        return int(p.opened)


def test_mcp_with_an_explicit_claim_holds() -> None:
    rows = run_invariants(
        ToolProviderSubject(lambda: stub_mcp(("echo",)), "mcp", CALLS, lambda: (stub_mcp(), "stall", {}))
    )
    assert [(i, v, d) for i, _, v, d in rows if v != "ok"] == []
    assert dict((i, v) for i, _, v, _ in rows)["TP-11"] == "ok"


def test_a_subject_that_names_no_successful_call_fails_instead_of_being_left_out() -> None:
    row = one_row(run_invariants(ToolProviderSubject(Good, "good", {}), ["TP-17"]))
    assert row[2] == "fail" and "calls" in row[3], row
