#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The bytes of a checkpoint of the product state do not change when the state is laid out differently.

Every step of every scenario of the kernel invariants is written as a checkpoint (``q_product_to_dict``, as JSON with
its keys in the order written) and held to a digest taken from the kernel before the peer states moved into one cell.
Set ``MAS_RECORD_CHECKPOINT_BYTES=1`` to write the digests again (only when the format is meant to change, which also
means a new checkpoint format number).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from mas.runtime.kernel.state import QProduct
from mas.runtime.kernel.state_serialize import q_product_from_dict, q_product_to_dict
from test_kernel_invariants import PATTERNS, SCENARIOS

GOLDEN = Path(__file__).with_name("cassettes") / "state_checkpoint_bytes.json"
pytestmark = pytest.mark.no_cassette


def _digest(q: QProduct) -> str:
    # The data of a design pattern is the pattern's own (two of them put run-dependent ids in it): its key stays.
    wire = {**q_product_to_dict(q), "dp_data": sorted(q.dp_data)}
    return hashlib.sha256(json.dumps(wire, separators=(",", ":")).encode()).hexdigest()[:12]


def _digests() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for scenario, make in SCENARIOS.items():
        for name, cls in PATTERNS.items():
            steps = []
            for inst, _trace in make(cls, name):
                steps.append(_digest(inst.kernel.q))
                wire = json.loads(json.dumps(q_product_to_dict(inst.kernel.q)))
                assert q_product_from_dict(wire) == inst.kernel.q
            out[f"{scenario}/{name}"] = steps
    return out


def test_the_default_state_is_written_in_the_same_key_order() -> None:
    assert list(q_product_to_dict(QProduct())) == [
        "ctrl",
        "dp",
        "model",
        "tool",
        "ctx",
        "memory",
        "session",
        "transport",
        "scheduled_egress",
        "inflight_kind",
        "hitl_holds",
        "hitl_gov_override",
        "call_cid",
        "cot_pass",
        "gov_retry_count",
        "tool_blacklist",
        "gov_state",
        "obs_state",
        "hitl_skip_committed",
        "hitl_block_committed",
        "hitl_tools_approved_turn",
        "hitl_results_approved_turn",
        "control_phase",
        "pending_engine_correlation_id",
        "outbound_waits",
        "inflight_correlation_ids",
        "pending_tool_name",
        "pending_tool_args",
        "pending_tools_by_cid",
        "call_slots",
        "pending_call_id",
        "parallel_tool_batch",
        "queued_tools",
        "offered_tools",
        "dp_data",
    ]


def test_every_step_of_every_scenario_is_written_as_the_same_bytes() -> None:
    got = _digests()
    if os.environ.get("MAS_RECORD_CHECKPOINT_BYTES"):
        GOLDEN.write_text(json.dumps(got, sort_keys=True, indent=0) + "\n", encoding="utf-8")
        return
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert sorted(got) == sorted(want)
    different = [key for key in want if got[key] != want[key]]
    assert different == []
