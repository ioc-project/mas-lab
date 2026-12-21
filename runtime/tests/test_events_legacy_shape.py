#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""events.jsonl stays readable by old readers: the fields of ``machine_step`` do not change, new ones are added only."""

from __future__ import annotations

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import spec, trace
from mas.runtime.run_artifact import make_events_artifact
from mas.runtime.schema.ingress import UserInputReceived

LEGACY_MACHINE_STEP = {
    "event": str,
    "machine": str,
    "input": str,
    "before": dict,
    "after": dict,
    "out": str,
    "accepted": bool,
    "cause": str,
}


@pytest.fixture
def events():
    seen: list[dict] = []
    old = trace.set_trace(True, sink=seen.append)
    yield seen
    trace.set_trace(old)


def test_machine_step_keeps_every_field_it_had_with_the_type_it_had(events) -> None:
    activation = spec.load("activation")
    activation.run((1, 0), "delegate", activation.params_for(limit=2))
    (event,) = events
    for name, kind in LEGACY_MACHINE_STEP.items():
        assert isinstance(event[name], kind), name
    assert set(event) - set(LEGACY_MACHINE_STEP) == {"instance"}  # the one attribute added


def test_a_kernel_built_with_observation_says_which_tables_it_runs_and_tags_its_steps(events) -> None:
    kernel = RuntimeKernel(config=KernelConfig(machine_events=True, agent_id="a1"))
    assert kernel.instance.startswith("a1:")
    (loaded,) = [e for e in events if e["event"] == "machines_loaded"]
    (table,) = loaded["machines"]
    scheduler = spec.load("dp_scheduler")
    assert (table["name"], table["sha256"]) == ("dp_scheduler", scheduler.sha256)
    assert table["signature"] is None
    assert table["proof"] == "unproven"
    assert loaded["instance"] == kernel.instance
    kernel.transition(UserInputReceived(user_turn_id="t1", text="hi"))
    steps = [e for e in events if e["event"] == "machine_step"]
    assert steps
    assert {e["instance"] for e in steps} == {kernel.instance}


def test_two_kernels_in_one_stream_are_told_apart(events) -> None:
    one = RuntimeKernel(config=KernelConfig(machine_events=True))
    two = RuntimeKernel(config=KernelConfig(machine_events=True))
    assert one.instance != two.instance


def test_a_kernel_built_without_observation_writes_nothing(events) -> None:
    trace.set_trace(None)
    RuntimeKernel(config=KernelConfig()).transition(UserInputReceived(user_turn_id="t1", text="hi"))
    assert events == []


def test_the_digest_is_of_the_parsed_file_so_layout_does_not_change_it() -> None:
    text = (spec.SPECS / "activation.yaml").read_text(encoding="utf-8")
    assert spec.loads(text).sha256 == spec.loads("# a comment\n\n" + text).sha256
    assert spec.loads(text).sha256 != spec.loads(text.replace("name: activation", "name: activation2")).sha256


def test_a_machine_may_say_its_version() -> None:
    text = (spec.SPECS / "activation.yaml").read_text(encoding="utf-8")
    assert spec.loads(text).version == ""
    assert spec.loads(text.replace("schema: machine/v1", "schema: machine/v1\nversion: '3'", 1)).version == "3"


def test_the_events_artifact_carries_the_tables_in_its_meta(tmp_path) -> None:
    machines = trace.describe([spec.load("activation")])
    assert make_events_artifact(tmp_path, "a1", machines).meta["machines"] == machines
    assert "machines" not in make_events_artifact(tmp_path, "a1").meta
