#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Invariants of changing a live session through the control API.

Two kinds of proof. *Conformance*: for every control call, what changed in the session (measured before and after)
is inside what the call declares in ``EFFECTS``, and a caller that declared nothing is refused with no trace left in
the session. *Consistency*: after any sequence of live changes, the agent is still one consistent agent: its spec
still validates, its revisions form one chain, its session knows the head, and a snapshot restores exactly.
"""

from __future__ import annotations

import json
import random

import pytest
from mas.ctl.session.control import SessionControl
from mas.ctl.session.live_change import changed_paths, introduced_findings, registered_readers
from mas.runtime.boundary.control.contract import ControlCapability, ControlDenied
from mas.runtime.boundary.control.effects import EFFECTS, covers
from mas.runtime.engine.inflight_llm import has_inflight
from mas.runtime.session import SpecRejected
from mas.runtime.session.state import ManifestRef
from test_spec_revision import _manager_with_session

MANIFEST = {
    "name": "agent",
    "spec": {
        "tools": [{"name": "lookup", "enabled": True}],
        "models": [{"id": "main", "model": "unlisted-model", "temperature": 0.7, "reasoning": {"effort": "low"}}],
        "communication": {"peers": [{"id": "billing"}]},
    },
}
TEMP = ".agent.spec.models[main].temperature"
EFFORT = ".agent.spec.models[main].reasoning.effort"


def _fingerprint(manager, sid: str) -> dict[str, object]:
    """Every resource the control API can change, as a value that differs when the resource changed."""
    session = manager.get(sid)
    return {
        ".session.lifecycle": session.status.value,
        ".session.queue": tuple((i.input_id, i.text) for i in manager.turn_queue.peek(sid)),
        ".session.inflight": (has_inflight(sid), bool(getattr(session.controller, "inflight", False))),
        ".session.working_memory": json.dumps(session.working_memory.export_session(sid), default=str, sort_keys=True),
        ".session.history": tuple(session.checkpoint_history),
        ".session.checkpoints": tuple(n.ref.snapshot_id for n in manager.snapshot_tree.list_nodes(sid)),
        ".agent.spec": manager.spec_log.latest(sid).content_hash,
    }


def _measured(before: dict, after: dict, spec_before: dict, spec_after: dict) -> list[str]:
    paths = [key for key in before if key != ".agent.spec" and before[key] != after[key]]
    return paths + changed_paths(spec_before, spec_after)


def _calls(manager, sid: str):
    """One valid call per control method, in an order that leaves each one something to do."""
    queued: list[str] = []
    yield "pause", lambda c: c.pause(sid, reason="t")
    yield "resume", lambda c: c.resume(sid)
    yield "send_message", lambda c: queued.append(c.send_message(sid, text="a"))
    yield "enqueue_input", lambda c: queued.append(c.enqueue_input(sid, text="b", source="t"))
    yield "reorder_queue", lambda c: c.reorder_queue(sid, list(reversed(queued)))
    yield "cancel_queued", lambda c: c.cancel_queued(sid, queued[0])
    yield "peek_queue", lambda c: c.peek_queue(sid)
    yield "inspect_queue", lambda c: c.inspect_queue(sid)
    yield "list_checkpoints", lambda c: c.list_checkpoints(sid)
    yield "disable_tool", lambda c: c.disable_tool(sid, name="lookup", reason="t")
    yield "enable_tool", lambda c: c.enable_tool(sid, name="lookup", reason="t")
    yield "disable_peer", lambda c: c.disable_peer(sid, name="billing", reason="t")
    yield "enable_peer", lambda c: c.enable_peer(sid, name="billing", reason="t")
    yield "layer_state", lambda c: c.layer_state(sid, layer="breaker")
    yield "set_spec_values", lambda c: c.set_spec_values(sid, changes={TEMP: 0.2}, reason="t")


def test_every_call_changes_only_what_it_declares() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    admin = SessionControl(manager, capability=ControlCapability(actor="admin", surface="admin"))
    seen = set()
    for method, call in _calls(manager, sid):
        before, spec_before = _fingerprint(manager, sid), manager.spec_log.current_spec(sid)
        call(admin)
        after, spec_after = _fingerprint(manager, sid), manager.spec_log.current_spec(sid)
        declared = [path for op, path in EFFECTS[method] if op == "write"]
        for path in _measured(before, after, spec_before, spec_after):
            # the session is measured by resource (``.session.queue``), a call declares a part of it (``.queue.input``)
            inside = any(covers(declared, path) or covers([path], d) for d in declared)
            assert method == "set_spec_values" or inside, (method, path, declared)
        seen.add(method)
    assert seen <= set(EFFECTS)


def test_a_caller_that_declared_nothing_is_refused_and_leaves_the_session_untouched() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    nothing = SessionControl(
        manager,
        capability=ControlCapability(actor="plugin:none", surface="plugin", reads=frozenset(), writes=frozenset()),
    )
    for method, call in _calls(manager, sid):
        if not EFFECTS[method]:
            continue  # set_spec_values: its paths are judged on the change, below
        before = _fingerprint(manager, sid)
        with pytest.raises((ControlDenied, IndexError)):  # IndexError: a later call that needs an earlier one's id
            call(nothing)
        assert _fingerprint(manager, sid) == before, method
    before = _fingerprint(manager, sid)
    with pytest.raises(ControlDenied):
        nothing.set_spec_values(sid, changes={TEMP: 0.2}, reason="t")
    assert _fingerprint(manager, sid) == before
    assert any(e.denied for e in manager.control_events)


def test_a_read_declaration_does_not_allow_a_write() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    reader = SessionControl(
        manager,
        capability=ControlCapability(
            actor="plugin:r", surface="plugin", reads=frozenset({".session.queue"}), writes=frozenset()
        ),
    )
    reader.peek_queue(sid)
    with pytest.raises(ControlDenied):
        reader.send_message(sid, text="no")
    with pytest.raises(ControlDenied):
        reader.inspect(sid)  # reads more than the queue


def _check_consistent(manager, sid: str, initial: dict) -> None:
    log = manager.spec_log
    revs = log._revs[sid]
    assert [r.revision for r in revs] == list(range(len(revs)))  # one chain, no gaps
    assert all(r.parent_revision == r.revision - 1 for r in revs[1:])
    head = log.latest(sid)
    assert head.content_hash == ManifestRef.from_content(log.current_manifest(sid)).content_hash
    session = manager.get(sid)
    assert session.spec_revision == head.revision  # the session knows the spec it runs
    assert introduced_findings(initial, log.current_spec(sid)) == []  # still a valid agent
    ids = [i.input_id for i in manager.turn_queue.peek(sid)]
    assert len(ids) == len(set(ids))


def test_any_sequence_of_live_changes_leaves_a_consistent_agent() -> None:
    rng = random.Random(7)
    plugin_writes = frozenset({".agent.spec.models", ".agent.spec.tools", ".session.queue", ".session.lifecycle"})
    for _ in range(8):
        manager, sid = _manager_with_session(MANIFEST)
        initial = manager.spec_log.current_spec(sid)
        control = SessionControl(
            manager, capability=ControlCapability(actor="plugin:fuzz", surface="plugin", writes=plugin_writes)
        )
        snap = manager.get(sid).take_snapshot(label="start")
        queued: list[str] = []
        for _ in range(20):
            op = rng.choice(["temp", "effort", "bad_effort", "tool", "queue", "cancel", "pause", "wild", "snapshot"])
            try:
                if op == "temp":
                    control.set_spec_values(sid, changes={TEMP: rng.choice([0.0, 0.3, 1.0])}, reason="f")
                elif op == "effort":
                    control.set_spec_values(sid, changes={EFFORT: rng.choice(["low", "high"])}, reason="f")
                elif op == "bad_effort":
                    control.set_spec_values(sid, changes={EFFORT: "hgih"}, reason="f")
                elif op == "tool":
                    getattr(control, rng.choice(["disable_tool", "enable_tool"]))(sid, name="lookup", reason="f")
                elif op == "queue":
                    queued.append(control.send_message(sid, text="x"))
                elif op == "cancel" and queued:
                    control.cancel_queued(sid, queued.pop())
                elif op == "pause":
                    control.pause(sid, reason="f")
                    control.resume(sid)
                elif op == "wild":  # outside what this plugin declared
                    control.set_spec_values(sid, changes={".agent.spec.description": "x"}, reason="f")
                elif op == "snapshot":
                    manager.get(sid).take_snapshot(label="mid")
            except (ControlDenied, SpecRejected):
                pass  # a refused change is part of the sequence; it must leave nothing behind
            _check_consistent(manager, sid, initial)
        manager.get(sid).restore_snapshot(snap)
        assert manager.spec_log.current_spec(sid) == initial
        assert manager.get(sid).spec_revision == 0


def test_a_refused_change_never_becomes_a_revision() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    control = SessionControl(
        manager, capability=ControlCapability(actor="plugin:p", surface="plugin", writes=frozenset({TEMP}))
    )
    head = manager.spec_log.latest(sid).revision
    for changes in ({EFFORT: "high"}, {TEMP: "hot"}, {TEMP: 0.1, EFFORT: "high"}):
        with pytest.raises((ControlDenied, SpecRejected)):
            control.set_spec_values(sid, changes=changes, reason="x")
        assert manager.spec_log.latest(sid).revision == head
    assert registered_readers()  # the engine's own reads are always there


def test_a_call_that_declares_a_write_is_seen_to_make_it() -> None:
    """A declaration nobody exercises proves nothing: each state resource a call declares as written changes
    in at least one call of the walk (the spec, the queue, the lifecycle)."""
    manager, sid = _manager_with_session(MANIFEST)
    admin = SessionControl(manager, capability=ControlCapability(actor="admin", surface="admin"))
    moved: set[str] = set()
    for _method, call in _calls(manager, sid):
        before, spec_before = _fingerprint(manager, sid), manager.spec_log.current_spec(sid)
        call(admin)
        after, spec_after = _fingerprint(manager, sid), manager.spec_log.current_spec(sid)
        moved.update(path for path in _measured(before, after, spec_before, spec_after))
    for path in (".session.lifecycle", ".session.queue", ".agent.spec.tools[*].enabled", TEMP):
        assert any(covers([path], m) or covers([m], path) for m in moved), path


def test_working_memory_is_measured_and_a_navigation_restores_it() -> None:
    from mas.runtime.boundary.context.working_memory_registry import WorkingMemorySnapshot

    manager, sid = _manager_with_session(MANIFEST)
    session = manager.get(sid)
    before = _fingerprint(manager, sid)
    session.working_memory.put(sid, "agent", WorkingMemorySnapshot(working_messages=[{"role": "user", "content": "x"}]))
    assert _fingerprint(manager, sid)[".session.working_memory"] != before[".session.working_memory"]
    assert any(path == ".session.working_memory.restore" for _op, path in EFFECTS["navigate"])
