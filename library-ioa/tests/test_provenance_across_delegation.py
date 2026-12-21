#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Provenance across delegation: every event a child agent emits traces back to the parent event that caused it.

A request enters agent ``a``, which delegates to ``b`` over the local protocol, which delegates to ``c`` over A2A (a
real server on a loopback port). Every agent writes a kernel event of its own. A judge then rebuilds the causal tree
from the written events alone (the ``events.jsonl`` of the run) and demands that it is connected: one root per trace,
every event's cause is an event of the file, and every event reaches the root. Dropping the trace in one codec leaves
an orphan, and the judge says so.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from library_ioa.plugins.a2a.agent_comm import A2AAgentComm
from library_ioa.plugins.mcp.client import MCPClient
from library_ioa.plugins.mcp.client.wrapper import MCPClientWrapper
from mas.library.standard.lib.comm.headers import bound_headers
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.agentcomm.stack import StackAgentComm
from mas.runtime.boundary.obs.transition import TransitionEvent
from mas.runtime.schema.transport import TransportEvent
from mas.runtime.transport import emit
from mas.runtime.transport.config import ProtocolTransportConfig, TransportObservabilityConfig
from mas.testkit.contracts.agent_comm import _serve_a2a

TRACE_SERVER = Path(__file__).parent / "mcp" / "_trace_server.py"


class EventsFile:
    """What a run writes: transport events and kernel events, one JSON line each (``events.jsonl``)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.write_text("")

    def emit(self, event: TransportEvent) -> None:  # a transport sink
        self.write(event.to_record())

    def write(self, row: dict[str, Any]) -> None:
        with self.path.open("a") as out:
            out.write(json.dumps(row, default=str) + "\n")

    def kernel_event(self, agent: str, what: str) -> None:
        """A step of an agent's own, as the kernel records it."""
        self.write(TransitionEvent(contract_id="tool", mealy_symbol=what, phase="start", agent_id=agent).to_dict())


def _ids(row: dict[str, Any]) -> tuple[str, str, str]:
    """``(trace, span, cause)`` of a row of either shape: a transport event keeps them in its attributes."""
    where = row.get("attributes") if row.get("category") == "transport" else row
    where = where or {}
    return (
        str(where.get("trace_id") or ""),
        str(where.get("span_id") or ""),
        str(where.get("parent_span_id") or ""),
    )


# Not caused by a message: an agent card is fetched (and served) before any message is sent, with no request to name.
OUT_OF_BAND = frozenset({"transport.discovery", "transport.session"})


def judge(path: Path, *, agents: set[str], protocols: set[str]) -> list[str]:
    """The problems of the causal tree rebuilt from the file alone; empty when the tree is connected.

    Connected is: every row of an agent names a trace; each trace has one root (an ingress event with no cause);
    every cause named is the span of an event in the file; every event reaches the root; and the agents and the
    protocols the run used are all in the tree."""
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    problems: list[str] = []
    spans: dict[str, dict[str, Any]] = {}
    for row in rows:
        trace, span, _cause = _ids(row)
        if span:
            if span in spans:
                problems.append(f"span {span} is the id of two events")
            spans[span] = row
    roots: dict[str, list[str]] = {}
    for row in rows:
        trace, span, cause = _ids(row)
        who = str(row.get("agent_id") or "")
        if row.get("kind") in OUT_OF_BAND:
            continue
        if not trace:
            problems.append(
                f"orphan: an event of {who!r} ({row.get('mealy_symbol') or row.get('kind')}) names no trace"
            )
            continue
        if not cause:
            if span:
                roots.setdefault(trace, []).append(span)
            else:
                problems.append(f"orphan: an event of {who!r} in trace {trace[:6]} names no cause")
            continue
        if cause not in spans:
            problems.append(f"orphan: an event of {who!r} names the cause {cause}, which no event in the file has")
    for trace, found in roots.items():
        if len(found) != 1:
            problems.append(f"trace {trace[:6]} has {len(found)} roots")
    reach: set[str] = set()
    for row in rows:
        trace, span, cause = _ids(row)
        node, seen = span or cause, set()
        while node and node in spans and node not in seen:
            seen.add(node)
            _t, _s, up = _ids(spans[node])
            if not up:
                reach.add(trace)
            node = up
    for row in rows:
        trace, span, cause = _ids(row)
        if trace and (span or cause) and trace not in reach:
            problems.append(f"an event of trace {trace[:6]} does not reach a root")
            break
    seen_agents = {str(r.get("agent_id") or "") for r in rows}
    seen_protocols = {str(r.get("protocol") or "") for r in rows if r.get("category") == "transport"}
    problems += [f"agent {a!r} is not in the tree" for a in sorted(agents - seen_agents)]
    problems += [f"protocol {p!r} is not in the tree" for p in sorted(protocols - seen_protocols)]
    return problems


@pytest.fixture
def events(tmp_path: Path):
    file = EventsFile(tmp_path / "events.jsonl")
    emit.reset()
    emit.bind_config(
        TransportObservabilityConfig(
            present=True, defaults=ProtocolTransportConfig(enabled=True, hooks=True, internals=True)
        )
    )
    emit.bind_sink(file)
    yield file
    emit.reset()


def _run_chain(events: EventsFile) -> str:
    """``a`` (the request) -> ``b`` over the local protocol -> ``c`` over A2A, each writing a kernel event."""
    port, handle = _serve_a2a("c", lambda task: (events.kernel_event("c", "c_work"), f"c-done:{task}")[1])
    try:

        async def turn(agent_id: str, task: str, *_rest: Any) -> str:
            assert agent_id == "b", agent_id
            events.kernel_event("b", "b_work")
            to_c = A2AAgentComm(f"http://127.0.0.1:{port}")
            to_c.agent_id = "b"
            return await StackAgentComm(layers=[to_c]).asend("c", task)

        to_b = StackAgentComm(layers=[LocalAgentComm(turn, agent_id="a", session="s1")])

        async def a_run(text: str) -> str:
            events.kernel_event("a", "a_work")
            return await to_b.asend("b", text)

        host = ReceiveHost(SessionTurnMailbox())
        host.bind("a", "s1", a_run)
        return host.run_request("a", "s1", "hello")
    finally:
        handle.close()


CHAIN = {"agents": {"a", "b", "c"}, "protocols": {"local", "a2a"}}


def test_a_three_agent_chain_over_two_protocols_is_one_connected_tree(events: EventsFile) -> None:
    assert _run_chain(events) == "c-done:hello"
    assert judge(events.path, **CHAIN) == []
    rows = [json.loads(line) for line in events.path.read_text().splitlines()]
    traces = {_ids(r)[0] for r in rows if r.get("kind") not in OUT_OF_BAND}
    assert len(traces) == 1, f"one request, {len(traces)} traces"


def test_the_child_event_of_c_reaches_the_request_through_both_hops(events: EventsFile) -> None:
    _run_chain(events)
    rows = [json.loads(line) for line in events.path.read_text().splitlines()]
    spans = {_ids(r)[1]: r for r in rows if _ids(r)[1]}
    (work,) = [r for r in rows if r.get("mealy_symbol") == "c_work"]
    path, node = [], _ids(work)[2]
    while node:
        row = spans[node]
        path.append(
            (row.get("protocol"), row.get("agent_id"), (row.get("attributes") or {}).get("event") or row["kind"])
        )
        node = _ids(row)[2]
    assert {p[0] for p in path} >= {"a2a", "local"}, f"the chain of causes {path} does not cross both protocols"
    assert path[-1][2] == "ingress", f"the chain of causes ends at {path[-1]}, not at the request"


def _drop_a2a_header(monkeypatch: pytest.MonkeyPatch) -> None:
    from library_ioa.plugins.a2a import agent_comm

    real = agent_comm.sendable
    monkeypatch.setattr(
        agent_comm, "sendable", lambda headers: {k: v for k, v in real(headers).items() if k != "traceparent"}
    )


def _forget_the_ingress(monkeypatch: pytest.MonkeyPatch) -> None:
    """The request's root is never written: every cause below it names an event that is not in the file."""
    from mas.library.standard.lib.comm import receive_host

    monkeypatch.setattr(receive_host, "_emit_ingress", lambda *a, **k: None)


def _stamp_no_provenance(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recorder stops tying events to their cause: no event names one."""
    monkeypatch.setattr(emit, "with_provenance", lambda event: event)


@pytest.mark.parametrize(
    "drop",
    [_drop_a2a_header, _forget_the_ingress, _stamp_no_provenance],
    ids=["a2a-codec-drops-traceparent", "root-never-written", "events-carry-no-cause"],
)
def test_a_broken_hop_or_recorder_fails_the_judge(
    events: EventsFile, monkeypatch: pytest.MonkeyPatch, drop: Any
) -> None:
    """Mutation: a codec drops ``traceparent``, or the root, or the cause. The tree is no longer connected and the
    judge says it."""
    drop(monkeypatch)
    _run_chain(events)
    problems = judge(events.path, **CHAIN)
    assert problems, "the judge passed a run whose provenance was broken"
    assert any("orphan" in p or "roots" in p or "not in the tree" in p for p in problems), problems


def test_a_trace_over_mcp_reaches_the_tool_as_a_child_of_the_call() -> None:
    """The client puts a child ``traceparent`` of the caller's in the request's ``_meta``; the tool runs in it."""
    import os

    # the server process imports the same checkout as this test
    env = {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    inner = MCPClient(command=sys.executable, args=[str(TRACE_SERVER)], env=env, transport="stdio")
    wrapper = MCPClientWrapper(inner)
    try:
        caller = "00-" + "7" * 32 + "-" + "e" * 16 + "-01"

        async def call(held: bool) -> dict[str, str]:
            with bound_headers({"traceparent": caller} if held else {}):
                result = await inner.call_tool("whose_trace", {})
            return json.loads(result["content"][0]["text"])

        seen = wrapper.run(call(True))
        assert seen["trace"] == "7" * 32, f"the tool ran in trace {seen['trace']!r}"
        assert seen["traceparent"].split("-")[1] == "7" * 32
        assert seen["traceparent"].split("-")[2] != "e" * 16, "the call is a span of its own, a child of the caller's"
        assert seen["span"] == seen["traceparent"].split("-")[2], "the tool's events name the call as their cause"
        none = wrapper.run(call(False))
        assert none["trace"] == "" and none["traceparent"] == "", "a call made in no trace was put in one"
    finally:
        wrapper.close()


def test_an_event_sent_on_a_hop_that_carries_no_headers_is_reported_not_dropped(events: EventsFile) -> None:
    """A stack over a link that carries no headers refuses a send that belongs to a trace, or reports it."""
    from mas.runtime.boundary.agentcomm.protocol import AgentCommError

    class NoHeaders:
        agent_id = "a"
        USES = frozenset({"delegation.send", "delegation.send_wait", "delegation.sender"})

        def __init__(self) -> None:
            self.got: list[str] = []

        def capabilities(self) -> dict[str, bool]:
            return {}

        async def asend(self, target: str, message: str, **_kw: Any) -> str:
            self.got.append(message)
            return "ok"

    link = NoHeaders()
    with bound_headers({"traceparent": "00-" + "5" * 32 + "-" + "c" * 16 + "-01"}):
        with pytest.raises(AgentCommError, match="provenance.not_carried"):
            asyncio.run(StackAgentComm(layers=[link]).asend("b", "refused"))
        assert link.got == []
        assert asyncio.run(StackAgentComm(layers=[link], untraced="report").asend("b", "reported")) == "ok"
    assert link.got == ["reported"]
    lost = [json.loads(line) for line in events.path.read_text().splitlines()]
    assert [r["attributes"]["event"] for r in lost] == ["provenance_not_carried"]
    assert lost[0]["attributes"]["trace_id"] == "5" * 32
