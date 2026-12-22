#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""normalize_call_kinds ."""

from __future__ import annotations

from mas.runtime.layers.call_kinds import (
    call_kind_matches,
    normalize_call_kinds,
    op_kind,
)


def test_normalize_call_kinds_maps_engine_ops() -> None:
    assert normalize_call_kinds("LLM_CALL") == ("llm",)
    assert normalize_call_kinds(["TOOL_HTTP", "llm"]) == ("tool", "llm")
    assert normalize_call_kinds(None) == ()
    assert op_kind("LLM_CALL") == "llm"
    assert op_kind("TOOL_CALL") == "tool"
    assert call_kind_matches("LLM_CALL", ("llm",))
    assert not call_kind_matches("TOOL_CALL", ("llm",))
    assert not call_kind_matches("LLM_CALL", ())
    assert not call_kind_matches("TOOL_CALL", ())
