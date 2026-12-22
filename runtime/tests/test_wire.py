#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wire format of the seam: canonical bytes, a bijection on the catalog, the same on any hash seed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from mas.runtime.machines import wire
from mas.runtime.schema import egress as out
from mas.runtime.schema import ingress as inn
from mas.runtime.schema.hitl import HitlResolveChoice

GOLDEN = Path(__file__).parent / "golden" / "wire.json"
SAMPLES: dict[str, tuple[str, object]] = {
    "call_llm": ("command", out.InvokeEngineIo(correlation_id=1, op="LLM_CALL")),
    "call_tool": (
        "command",
        out.InvokeEngineIo(correlation_id=2, op="TOOL_CALL", destructive=True, call_id="c-2", parent_call_id="c-1"),
    ),
    "reply": (
        "command",
        out.EmitClientResponse(content="é密", artifacts=({"b": 1, "a": [1, 2]},), stream_chunks=("x",)),
    ),
    "ask_human": (
        "command",
        out.EmitHitlRequest(
            request_id=3,
            question="Run it?",
            choices=["yes"],
            pending_schedule="TOOL_CALL",
            offered_actions=[HitlResolveChoice.ALLOW, HitlResolveChoice.BLOCK],
            context_data={"z": None, "a": {"k": [True]}},
        ),
    ),
    "error": ("command", out.RaiseBoundaryError(code="GOV_BLOCK", recoverable=False, message="no", policy_name="p")),
    "ctx": ("command", out.RequestCtxAssembly(collect_id="c", operator_context="steer")),
    "nothing": ("command", out.NoOp()),
    "user": (
        "answer",
        inn.UserInputReceived(user_turn_id="t", text="hi", task_id="task", session_id="s", upstream_correlation_id=4),
    ),
    "pause": ("answer", inn.LifecyclePause(reason="r")),
    "resume": ("answer", inn.LifecycleResume()),
    "abort": ("answer", inn.LifecycleAbort(reason="r")),
    "model_return": (
        "answer",
        inn.EngineIoReturn(
            correlation_id=1,
            tool_name="t",
            tool_arguments={"y": 1, "x": 2},
            parallel_tools=(inn.ToolCallSpec(tool_name="u"),),
            text="ok",
            usage={"out": 3, "in": 5},
            pricing={"in": 0.5},
            cache_status="hit",
            cache_events=[{"k": "v"}],
        ),
    ),
    "ctx_done": ("answer", inn.CtxAssemblyComplete(collect_id="c")),
    "approve": ("answer", inn.HitlApprove()),
    "resolve": (
        "answer",
        inn.HitlResolve(request_id=3, resolution=HitlResolveChoice.SKIP, answer={"b": 1}, operator_context={"o": 1}),
    ),
    "steer": ("answer", inn.OperatorSteerReceived(steer_id="s1", context_text="c")),
}


def test_every_symbol_of_the_catalog_has_a_sample_and_a_golden_encoding() -> None:
    assert {type(s).__name__ for r, s in SAMPLES.values() if r == "command"} == set(wire.COMMANDS)
    assert {type(s).__name__ for r, s in SAMPLES.values() if r == "answer"} == set(wire.ANSWERS)
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert {k: wire.encode(s).decode() for k, (_r, s) in SAMPLES.items()} == golden


@pytest.mark.parametrize("name", SAMPLES)
def test_decode_of_encode_is_the_identity_and_the_bytes_are_canonical(name: str) -> None:
    role, symbol = SAMPLES[name]
    data = wire.encode(symbol)
    assert wire.decode(data, role) == symbol
    assert wire.encode(wire.decode(data, role)) == data
    text = data.decode()
    assert json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"), ensure_ascii=False) == text


def test_a_value_the_wire_cannot_carry_is_refused() -> None:
    with pytest.raises(ValueError, match="2"):
        wire.encode(out.EmitClientResponse(artifacts=({"n": 2**60},)))
    with pytest.raises(ValueError):
        wire.encode(inn.EngineIoReturn(correlation_id=1, pricing={"x": float("nan")}))
    with pytest.raises(ValueError):
        wire.decode(b'{"kind":"NO_SUCH"}', "answer")


def test_the_kind_of_a_command_names_its_op_and_every_kind_is_listed() -> None:
    assert wire.kind_of(SAMPLES["call_tool"][1]) == "InvokeEngineIo.TOOL_CALL"
    assert wire.kind_of(SAMPLES["reply"][1]) == "EmitClientResponse"
    assert {wire.kind_of(s) for r, s in SAMPLES.values() if r == "command"} <= set(wire.command_kinds())
    assert len(wire.command_kinds()) == len(set(wire.command_kinds())) == 9


def test_the_bytes_do_not_depend_on_the_hash_seed() -> None:
    code = (
        "from tests.test_wire import SAMPLES\n"
        "from mas.runtime.machines import wire\n"
        "print(sorted((k, wire.encode(s).decode()) for k, (_r, s) in SAMPLES.items()))\n"
    )
    root = str(Path(__file__).parents[1])
    runs = {
        subprocess.run([sys.executable, "-R", "-c", code], cwd=root, capture_output=True, text=True, check=True).stdout
        for _ in range(3)
    }
    assert len(runs) == 1
