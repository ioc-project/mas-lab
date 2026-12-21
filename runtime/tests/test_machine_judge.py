#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The offline trace judge: a run is consistent with a table, or it says at which line it is not."""

from __future__ import annotations

import json

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import spec, trace
from mas.runtime.machines.judge import judge, read_events
from mas.runtime.schema.ingress import CtxAssemblyComplete, EngineIoReturn, UserInputReceived

SCHEDULER = spec.load("dp_scheduler")


def run_turn(kernels: int = 1) -> list[str]:
    """The ``events.jsonl`` lines of ``kernels`` kernels that each ran a turn, their steps interleaved."""
    seen: list[dict] = []
    old = trace.set_trace(True, sink=seen.append)
    try:
        ks = [RuntimeKernel(config=KernelConfig(machine_events=True, agent_id=f"a{i}")) for i in range(kernels)]
        for k in ks:
            k.transition(UserInputReceived(user_turn_id="t", text="hi"))
        for k in ks:
            k.transition(CtxAssemblyComplete())
        for k in ks:
            k.transition(
                EngineIoReturn(
                    correlation_id=k.run.allocated_high, response_kind="MODEL_TEXT", next_step="STOP", text="ok"
                )
            )
    finally:
        trace.set_trace(old)
    return [json.dumps(e) for e in seen]


def test_a_run_of_the_kernel_is_consistent_with_its_table_and_says_which_table() -> None:
    verdict = judge(read_events(run_turn()), SCHEDULER)
    assert verdict.ok, verdict
    assert SCHEDULER.sha256 in str(verdict)
    assert verdict.attested


def test_kernels_interleaved_in_one_file_are_judged_each_by_itself() -> None:
    assert judge(read_events(run_turn(3)), SCHEDULER).ok


def test_a_step_that_was_changed_is_found_at_its_line() -> None:
    lines = run_turn()
    index = next(i for i, line in enumerate(lines) if '"input": "ctx"' in line)
    event = json.loads(lines[index])
    event["after"]["phase"] = "IDLE"
    lines[index] = json.dumps(event)
    verdict = judge(read_events(lines), SCHEDULER)
    assert not verdict.ok
    assert verdict.line == index + 1
    assert f"line {index + 1}" in str(verdict)
    assert "table says" in str(verdict)


def test_a_missing_step_breaks_the_continuity() -> None:
    lines = run_turn()
    index = next(i for i, line in enumerate(lines) if '"input": "ctx"' in line)
    del lines[index]
    verdict = judge(read_events(lines), SCHEDULER)
    assert verdict.state == "inconsistent"
    assert "after the step before it" in str(verdict)


def test_a_step_recorded_refused_that_the_table_accepts_is_found() -> None:
    lines = run_turn()
    index = next(i for i, line in enumerate(lines) if '"accepted"' in line)  # a step of the table, not a kernel row
    event = json.loads(lines[index])
    event["accepted"] = not event["accepted"]
    lines[index] = json.dumps(event)
    assert judge(read_events(lines), SCHEDULER).state == "inconsistent"


def test_a_run_that_loaded_another_version_of_the_table_is_refused_unless_forced() -> None:
    lines = run_turn()
    loaded = json.loads(lines[0])
    assert loaded["event"] == "machines_loaded"
    loaded["machines"][0]["sha256"] = "0" * 64
    lines[0] = json.dumps(loaded)
    verdict = judge(read_events(lines), SCHEDULER)
    assert verdict.state == "refused"
    forced = judge(read_events(lines), SCHEDULER, force=True)
    assert forced.ok
    assert "unattested" in str(forced)
    assert not forced.attested


def test_a_run_that_does_not_say_which_table_is_judged_and_called_unattested() -> None:
    lines = [line for line in run_turn() if "machines_loaded" not in line]
    verdict = judge(read_events(lines), SCHEDULER)
    assert verdict.ok
    assert "unattested" in str(verdict)


def test_a_digest_that_is_not_the_table_given_is_refused() -> None:
    assert judge(read_events(run_turn()), SCHEDULER, sha256="f" * 64).state == "refused"
    assert judge(read_events(run_turn()), SCHEDULER, sha256=SCHEDULER.sha256).ok


def test_a_run_with_no_steps_and_no_mapping_cannot_be_judged() -> None:
    verdict = judge(read_events(['{"event": "tool_call_start"}']), SCHEDULER)
    assert verdict.state == "cannot_judge"
    assert not verdict.ok


MAPPING = {
    "inputs": [
        {"event": "user_input", "input": "user"},
        {"event": "ctx_done", "input": "ctx"},
        {"event": "llm_end", "when": "finish == 'stop'", "input": "llm_stop"},
        {"event": "llm_end", "when": "finish == 'tool'", "input": ["llm_tool", "llm_tool_held"]},
    ],
    "outputs": [{"event": "llm_start", "out": "call_llm"}, {"event": "answer", "out": "answer"}],
}


def domain(*names: tuple[str, dict]) -> list[str]:
    return [json.dumps({"event": name, **fields}) for name, fields in names]


def test_a_domain_trace_is_judged_by_the_outputs_the_table_asked_for() -> None:
    lines = domain(
        ("user_input", {}), ("ctx_done", {}), ("llm_start", {}), ("llm_end", {"finish": "stop"}), ("answer", {})
    )
    verdict = judge(read_events(lines), SCHEDULER, mapping=MAPPING)
    assert verdict.ok, verdict


def test_a_domain_trace_that_calls_the_model_without_a_context_is_inconsistent() -> None:
    lines = domain(("user_input", {}), ("llm_start", {}))
    verdict = judge(read_events(lines), SCHEDULER, mapping=MAPPING)
    assert verdict.state == "inconsistent"
    assert verdict.line == 2


def test_a_mapping_tries_every_path_of_an_input_given_as_a_list() -> None:
    lines = domain(("user_input", {}), ("ctx_done", {}), ("llm_end", {"finish": "tool"}))
    assert judge(read_events(lines), SCHEDULER, mapping=MAPPING).ok


def test_a_domain_trace_with_none_of_the_mapped_events_cannot_be_judged() -> None:
    verdict = judge(read_events(domain(("noise", {}))), SCHEDULER, mapping=MAPPING)
    assert verdict.state == "cannot_judge"


def test_lines_that_are_not_events_are_skipped() -> None:
    assert read_events(["", "not json", "[1]", '{"event": "x"}']) == [(4, {"event": "x"})]


@pytest.mark.parametrize("machine", ["activation", "dp_batch"])
def test_a_table_without_steps_in_the_run_cannot_be_judged(machine: str) -> None:
    assert judge(read_events(run_turn()), spec.load(machine)).state in {"cannot_judge", "refused"}
