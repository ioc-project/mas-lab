#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The state of a session is a value (canonical JSON) and a recorded run replays to the same state hashes."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.runtime.contracts.context_host import WorkingMemorySnapshot
from mas.runtime.driver.executors import clock
from mas.runtime.machines import replay as rp
from mas.runtime.machines import spec, trace, wire
from mas.runtime.session import ManifestRef, Session, SessionLineage, SessionStatus
from mas.runtime.session import value as session_value
from test_kernel_invariants import PATTERNS, SCENARIOS

pytestmark = pytest.mark.no_cassette


# ---- the canonical form ------------------------------------------------------------------------------------------


def test_the_same_value_has_the_same_bytes_whatever_the_order_of_its_keys() -> None:
    a = {"b": [1, {"y": 2, "x": 1}], "a": "é"}
    b = {"a": "é", "b": [1, {"x": 1, "y": 2}]}
    assert wire.dumps(a) == wire.dumps(b) == '{"a":"é","b":[1,{"x":1,"y":2}]}'.encode()
    assert json.loads(wire.dumps(a)) == a
    assert wire.digest(a) == wire.digest(b) != wire.digest({**a, "a": "e"})


def test_a_value_that_is_not_a_value_of_the_wire_is_refused() -> None:
    with pytest.raises(ValueError):
        wire.dumps({"n": float("nan")})
    with pytest.raises(ValueError):
        wire.dumps({"n": [2**53 + 1]})


# ---- snapshot and restore ----------------------------------------------------------------------------------------


def _session(inst, turn: int = 2) -> Session:
    registry = WorkingMemoryRegistry()
    registry.put(
        "s1",
        "agent-1",
        WorkingMemorySnapshot(
            turn_history=[(1, "hello")],
            committed_messages=[{"role": "user", "content": "hello"}],
            conversation_chunks=None,
            working_messages=[],
            open_tool_call_id="",
            synced_tool_result_cids=[],
        ),
    )
    return Session(
        session_id="s1",
        instance=inst,
        controller=SimpleNamespace(_turn=turn, agent_id="agent-1", restore_turn=lambda n: setattr(inst, "_turn", n)),
        working_memory=registry,
        lineage=SessionLineage(session_id="s1"),
        manifest_ref=ManifestRef.from_content({"name": "agent-1", "spec": {"x": [1, 2]}}),
    )


def _steps(make, cls, name):
    """The steps of one scenario, each read with the clock of E-CLOCK pinned: the state holds what the clock said, so
    two runs agree when the clock does (a replay is fed the recorded reading)."""
    steps = iter(make(cls, name))
    while True:
        with patch.object(clock, "wall", lambda: 1_000.0):
            try:
                item = next(steps)
            except StopIteration:
                return
        yield item


def _states():
    for scenario, make in SCENARIOS.items():
        for name, cls in PATTERNS.items():
            for step, (inst, _trace) in enumerate(_steps(make, cls, name)):
                yield f"{scenario}/{name}/{step}", inst


def test_every_step_of_every_scenario_round_trips_through_canonical_json_byte_for_byte() -> None:
    count = 0
    for label, inst in _states():
        session = _session(inst)
        data = session_value.snapshot(session)
        assert data == wire.dumps(json.loads(data)), label  # it is its own canonical form
        # restore into the state the kernel is in after something else happened, then compare
        before = inst.snapshot()
        session.status, session.backtrack_count = SessionStatus.PAUSED, 9
        session.working_memory.clear_session("s1")
        session_value.restore(session, data)
        assert session_value.snapshot(session) == data, label
        assert inst.snapshot() == before, label
        count += 1
    assert count > 50


def test_a_restore_puts_back_the_session_not_only_the_kernel() -> None:
    _label, inst = next(iter(_states()))
    session = _session(inst, turn=3)
    session.status, session.pause_reason, session.backtrack_count, session.spec_revision = (
        SessionStatus.PAUSED,
        "operator",
        2,
        5,
    )
    data = session_value.snapshot(session)
    session.status, session.pause_reason, session.backtrack_count, session.spec_revision = (
        SessionStatus.ACTIVE,
        "",
        0,
        0,
    )
    session.manifest_ref = None
    session.working_memory.clear_session("s1")
    session.controller.restore_turn(0)
    session_value.restore(session, data)
    assert (session.status, session.pause_reason, session.backtrack_count, session.spec_revision) == (
        SessionStatus.PAUSED,
        "operator",
        2,
        5,
    )
    assert session.manifest_ref.content == {"name": "agent-1", "spec": {"x": [1, 2]}}
    assert inst._turn == 3
    assert session.working_memory.export_session("s1")[0]["committed_messages"][0]["content"] == "hello"


def test_a_state_of_another_session_or_format_is_refused_and_changes_nothing() -> None:
    _label, inst = next(iter(_states()))
    session = _session(inst)
    data = session_value.value(session)
    before = session_value.snapshot(session)
    for bad in ({**data, "session_id": "other"}, {**data, "format": 99}):
        with pytest.raises(ValueError):
            session_value.restore(session, bad)
    assert session_value.snapshot(session) == before


def test_the_digest_follows_the_state_and_only_the_state() -> None:
    states = [(label, session_value.digest(_session(inst))) for label, inst in _states()]
    assert session_value.digest(_session(next(iter(_states()))[1])) == states[0][1]
    assert len({d for _label, d in states}) > 10  # states that differ have different hashes


# ---- replay ------------------------------------------------------------------------------------------------------


def _recorded() -> list[dict]:
    """The machine_step events of a kernel run, and of some steps of the tables with state."""
    got: list[dict] = []
    old = trace.set_trace(True, sink=got.append)
    try:
        for _label, _inst in _states():
            pass
        activation = spec.load("activation")
        state = activation.initial()
        for name in ("start", "delegate", "delegate", "finish"):
            try:
                state, _out, _ok = activation.run(state, name, activation.params_for(limit=2))
            except spec.Refusal:
                pass
    finally:
        trace.set_trace(old)
    return got


def test_a_recorded_run_replays_to_the_same_states() -> None:
    events = _recorded()
    result = rp.replay(events)
    assert result.ok, result.problems[:3]
    assert result.rows > 100 and result.driven >= 3
    assert result.steps == len(events) == result.rows + result.driven + result.unchecked
    assert rp.replay(events).hashes == result.hashes  # replaying twice is the same


def test_a_changed_step_is_found_by_the_replay_and_changes_the_hashes() -> None:
    events = _recorded()
    clean = rp.replay(events)
    i = next(n for n, e in enumerate(events) if e["machine"] == "dp_laws")
    tampered = [dict(e) for e in events]
    tampered[i]["after"] = {**tampered[i]["after"], "ctrl": "nowhere"}
    result = rp.replay(tampered)
    assert not result.ok and "dp_laws" in result.problems[0]
    assert result.hashes != clean.hashes
    j = next(n for n, e in enumerate(events) if e["machine"] == "kernel")
    wrong = [dict(e) for e in events]
    wrong[j]["row"] = "verdict.999"
    assert not rp.replay(wrong).ok


def test_the_events_of_a_file_are_read_back_and_replayed(tmp_path: Path) -> None:
    events = _recorded()
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [{"event": "other"}, *events]) + "\nnot json\n", encoding="utf-8")
    assert rp.replay(rp.read(path.read_text(encoding="utf-8").splitlines())).hashes == rp.replay(events).hashes


def test_a_table_with_params_is_driven_only_when_the_params_are_given() -> None:
    machine = spec.load("activation")
    got: list[dict] = []
    old = trace.set_trace(True, sink=got.append)
    try:
        machine.run((0, 0), "start", machine.params_for(limit=1))
    finally:
        trace.set_trace(old)
    assert rp.replay(got).unchecked == 1
    assert rp.replay(got, {"activation": machine.params_for(limit=1)}).driven == 1


# ---- determinism -------------------------------------------------------------------------------------------------

_CHILD = """
import sys
sys.path.insert(0, {tests!r})
from mas.runtime.machines import replay, trace
from mas.runtime.session import value
import test_state_value_replay as t
got = []
trace.set_trace(True, sink=got.append)
digests = [value.digest(t._session(inst)) for _l, inst in t._states()]
trace.set_trace(False)
print(replay.replay(got).hashes, digests)
"""


def test_the_state_hashes_are_the_same_on_two_hash_seeds() -> None:
    def run(seed: str) -> str:
        env = {**__import__("os").environ, "PYTHONHASHSEED": seed}
        done = subprocess.run(
            [sys.executable, "-c", _CHILD.format(tests=str(Path(__file__).parent))],
            capture_output=True,
            text=True,
            env=env,
            check=False,
            timeout=300,
        )
        assert done.returncode == 0, done.stderr[-2000:]
        return done.stdout

    first = run("1")
    assert first.strip() and first == run("4242")
