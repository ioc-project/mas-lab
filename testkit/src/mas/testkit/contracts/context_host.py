#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The context host conformance kit: what the driver and the session ask of the object that holds the conversation.

The driver gives the host the kernel's request to assemble context, tells it when a turn starts and ends and copies the
facts a step logged into it. The session saves its state as a value and restores it, and never looks inside. A host is
conformant when, over a scripted conversation:

- ``declares_itself``: it carries a parameter schema (an object schema), declares capabilities from the known set, and
  has session handles the session can replace;
- ``completes_with_the_request_id``: ``complete`` answers with the ``collect_id`` of the request, whatever it carries;
- ``state_round_trips``: the state a host exports, imported into a fresh host and exported again, is the same bytes
  (canonical JSON): the checkpoint of a session is a function of its state;
- ``state_is_a_value``: the exported state shares nothing mutable with the host, and the host shares none with the
  state it imported;
- ``commit_is_idempotent``: a turn committed twice (a human pause then the resume) does not duplicate the user row;
- ``project_is_idempotent``: the same ledger rows projected twice add nothing (a replay projects them again);
- ``reset_forgets_the_turns``: ``reset_conversation`` empties the buffer; ``clear_state`` does too;
- ``binding_twice_is_harmless``: ``bind_state`` into a session registry twice declares the same maps once.

Run it in pytest::

    class TestMyHost(ContextHostConformance):
        make = staticmethod(MyHost)
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from mas.runtime.contracts.context_host import CAPABILITIES, WorkingMemorySnapshot
from mas.runtime.contracts.session_handles import SessionHandles
from mas.runtime.schema.egress import RequestCtxAssembly
from mas.runtime.schema.ingress import CtxAssemblyComplete
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()

KNOWN_CAPABILITIES = frozenset({"archive", "persistent_working_memory", "shallow_checkpoint"})
COLLECT_IDS = ("default", "c-1", "9", "")


@dataclass
class ContextHostSubject:
    make: Callable[[], Any]
    name: str


def declared(_subject: ContextHostSubject) -> set[str]:
    return set()


def state_bytes(state: WorkingMemorySnapshot) -> bytes:
    """The state as a checkpoint writes it: canonical JSON (sorted keys, no spaces)."""
    return json.dumps(dataclasses.asdict(state), sort_keys=True, separators=(",", ":")).encode()


def _tool_rows() -> list[Any]:
    """Two rows of a ledger: the model asks for a tool, the tool answers."""
    return [
        SimpleNamespace(
            response_kind="MODEL_TEXT",
            next_step="TOOL_CALL",
            correlation_id=7,
            tool_name="lookup",
            tool_arguments={"q": "x"},
            text="",
            finish_reason="tool_calls",
            provider_state=None,
        ),
        SimpleNamespace(
            response_kind="TOOL_RESULT", next_step="", correlation_id=7, text="found", call_id="", finish_reason=""
        ),
    ]


def converse(host: Any, turns: int = 2) -> Any:
    """Drive ``host`` through ``turns`` turns of one tool round each; return it."""
    for n in range(1, turns + 1):
        host.note_user_input(f"question {n}")
        host.project(_tool_rows())
        asyncio.run(host.note_agent_response(f"answer {n}"))
    return host


@invariant(
    "CH-01",
    "It carries an object parameter schema and capabilities of the known set, and holds session handles the session "
    "can replace.",
)
def _declares(s: ContextHostSubject) -> None:
    host = s.make()
    schema = getattr(host, "PARAMS_SCHEMA", None)
    assert isinstance(schema, dict) and schema.get("type") == "object", (
        f"{s.name}: PARAMS_SCHEMA is not an object schema"
    )
    caps = getattr(host, "CAPABILITIES", None)
    assert isinstance(caps, frozenset) and caps <= KNOWN_CAPABILITIES, f"{s.name}: capabilities {caps!r} are not known"
    assert CAPABILITIES == KNOWN_CAPABILITIES, "the kit and the contract disagree on the known capabilities"
    assert isinstance(host.handles, SessionHandles), f"{s.name}: handles is {type(host.handles).__name__}"
    mine = SessionHandles(session_id="s")
    host.handles = mine
    assert host.handles is mine, f"{s.name}: the handles the session gave were not kept"


@invariant("CH-02", "``complete`` answers with the collect id of the request, with or without operator context.")
def _completes(s: ContextHostSubject) -> None:
    host = s.make()
    for collect_id in COLLECT_IDS:
        for operator in ("", "steer: now"):
            got = host.complete(RequestCtxAssembly(collect_id=collect_id, operator_context=operator))
            assert isinstance(got, CtxAssemblyComplete), f"{s.name}: answered {type(got).__name__}"
            assert got.collect_id == collect_id, f"{s.name}: answered {got.collect_id!r} for request {collect_id!r}"


@invariant("CH-03", "The state exported, imported into a fresh host and exported again is the same bytes.")
def _round_trips(s: ContextHostSubject) -> None:
    first = converse(s.make()).export_state()
    assert isinstance(first, WorkingMemorySnapshot), f"{s.name}: exported {type(first).__name__}"
    fresh = s.make()
    fresh.import_state(first)
    second = fresh.export_state()
    assert state_bytes(second) == state_bytes(first), f"{s.name}: the state changed through a round trip"
    assert first.committed_messages, f"{s.name}: two committed turns left no committed message"
    assert [t[0] for t in first.turn_history] == ["question 1", "question 2"], f"{s.name}: {first.turn_history}"


@invariant(
    "CH-04", "The exported state shares nothing mutable with the host, nor does the host with the state it took."
)
def _is_a_value(s: ContextHostSubject) -> None:
    host = converse(s.make())
    state = host.export_state()
    before = state_bytes(state)
    host.note_user_input("one more")
    asyncio.run(host.note_agent_response("and an answer"))
    assert state_bytes(state) == before, f"{s.name}: a turn after the export changed the state exported"
    given = copy.deepcopy(state)
    fresh = s.make()
    fresh.import_state(given)
    kept = state_bytes(fresh.export_state())
    given.committed_messages.append({"role": "user", "content": "smuggled"})
    given.turn_history.append(("smuggled", "smuggled"))
    assert state_bytes(fresh.export_state()) == kept, f"{s.name}: the host aliases the state it was given"


@invariant("CH-05", "A turn committed twice does not duplicate the user row.")
def _commit_twice(s: ContextHostSubject) -> None:
    host = s.make()
    host.note_user_input("only question")
    asyncio.run(host.note_agent_response("the answer"))
    once = state_bytes(host.export_state())
    asyncio.run(host.note_agent_response("the answer"))
    assert state_bytes(host.export_state()) == once, f"{s.name}: committing the same turn twice changed the state"


@invariant("CH-06", "The same ledger rows projected twice add nothing.")
def _project_twice(s: ContextHostSubject) -> None:
    host = s.make()
    host.note_user_input("question")
    host.project(_tool_rows())
    once = state_bytes(host.export_state())
    host.project(_tool_rows())
    assert state_bytes(host.export_state()) == once, f"{s.name}: projecting the same rows again changed the state"
    host.project([])
    host.project(None)
    assert state_bytes(host.export_state()) == once, f"{s.name}: projecting no row changed the state"


@invariant("CH-07", "``reset_conversation`` and ``clear_state`` leave no turn and no committed message.")
def _reset(s: ContextHostSubject) -> None:
    for forget in (lambda h: h.reset_conversation(), lambda h: h.clear_state()):
        host = converse(s.make())
        host.keep_context("kept for good")
        forget(host)
        state = host.export_state()
        assert not state.turn_history and not state.committed_messages and not state.working_messages, (
            f"{s.name}: something of the conversation is left after forgetting it: {state}"
        )


@invariant("CH-08", "``bind_state`` into a session registry twice declares the same maps once.")
def _binds_once(s: ContextHostSubject) -> None:
    from mas.runtime.state.registry import StateRegistry

    host = s.make()
    registry = StateRegistry()
    host.bind_state(registry, agent_id="kit-agent")
    names = sorted(registry.snapshot())
    host.bind_state(registry, agent_id="kit-agent")
    assert sorted(registry.snapshot()) == names, f"{s.name}: a second bind changed the maps: {names}"


class ListContextHost:
    """The reference host: the transcript in lists, nothing else. It is also what a test of the driver can stand on."""

    PARAMS_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {}}
    CAPABILITIES = frozenset({"persistent_working_memory"})

    def __init__(self) -> None:
        self.handles = SessionHandles()
        self.turn_history: list[tuple[str, str]] = []
        self.committed: list[dict[str, Any]] = []
        self.working: list[dict[str, Any]] = []
        self.kept: list[str] = []
        self._user = ""
        self._seen: set[tuple[int, str]] = set()

    def complete(self, request: RequestCtxAssembly) -> CtxAssemblyComplete:
        return CtxAssemblyComplete(collect_id=request.collect_id)

    def note_user_input(self, text: str, content: Any = None) -> None:
        self._user = text
        self.working = []
        self._seen = set()

    async def note_agent_response(self, text: str) -> None:
        if self._user:
            self.committed.append({"role": "user", "content": self._user})
            self.turn_history.append((self._user, text))
            self._user = ""
        self.committed.extend(self.working)
        last = self.committed[-1] if self.committed else {}
        if text.strip() and not (last.get("role") == "assistant" and last.get("content") == text):
            self.committed.append({"role": "assistant", "content": text})
        self.working = []

    def project(self, rows: Any) -> None:
        for row in rows or ():
            cid = int(getattr(row, "correlation_id", 0) or 0)
            key = (cid, row.response_kind)
            if key in self._seen:
                continue
            if row.response_kind == "MODEL_TEXT" and row.next_step == "TOOL_CALL":
                self.working.append({"role": "assistant", "tool_call": row.tool_name, "id": f"call_{cid}"})
            elif row.response_kind == "TOOL_RESULT":
                self.working.append({"role": "tool", "id": f"call_{cid}", "content": row.text})
            else:
                continue
            self._seen.add(key)

    def reset_conversation(self) -> None:
        self.clear_state()
        self._user = ""

    def keep_context(self, text: str) -> None:
        self.kept.append(text)

    def export_state(self) -> WorkingMemorySnapshot:
        return WorkingMemorySnapshot(
            turn_history=list(self.turn_history),
            committed_messages=[dict(m) for m in self.committed],
            working_messages=[dict(m) for m in self.working],
        )

    def import_state(self, state: WorkingMemorySnapshot) -> None:
        self.turn_history = list(state.turn_history)
        self.committed = [dict(m) for m in state.committed_messages]
        self.working = [dict(m) for m in state.working_messages]

    def clear_state(self) -> None:
        self.turn_history, self.committed, self.working, self._seen = [], [], [], set()

    def bind_state(self, registry: Any, *, agent_id: str) -> None:
        return None


KIT = Kit(INVARIANTS, "context_host", declared)
run_invariants = KIT.run


def subject_for(cls: type, plugin_name: str, params: dict) -> ContextHostSubject:
    return ContextHostSubject(lambda: cls(**params), plugin_name)


class ContextHostConformance(Conformance):
    """Pytest mixin: subclass it and set ``make``; every invariant runs as a test."""

    kit = KIT

    make: Callable[[], Any]

    def _subject(self) -> ContextHostSubject:
        return ContextHostSubject(self.make, type(self).__name__)
