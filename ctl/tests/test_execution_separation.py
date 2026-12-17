#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

from mas.ctl.validate import validate_data
from mas.ctl.validate.separation import check_separation


def test_agent_spec_execution_rejected_by_the_schema():
    agent = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "a"},
        "spec": {"description": "d", "execution": {"cache": {"enabled": True}}},
    }
    result = validate_data(agent, kind="agent", strict=True, resolve_refs=False)
    assert any("spec.execution" in i.message and "RuntimeEngine" in i.message for i in result.issues)


def test_overlay_separation_ignores_canvas_node_id_model_slot():
    violations = check_separation(
        {
            "kind": "Overlay",
            "spec": {"target": {"kind": "MAS", "name": "qa-mas"}, "patch": {}},
            "x-canvas-node-ids": {"qa-agent": {"model": "node_98e08fad"}},
        },
        "overlay",
    )
    assert violations == []
