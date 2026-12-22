#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Driver ExchangeRecord is structured data, not a pretty-printed dump."""

from __future__ import annotations

from types import SimpleNamespace

from mas.runtime.contracts.engine import describe_call
from mas.runtime.driver.driver import engine_manifest, engine_model_id
from mas.runtime.driver.executors.calls import request_record
from mas.runtime.driver.obs_tap import ExchangeSnapshot
from mas.runtime.schema.egress import InvokeEngineIo


def _world(engine, q):
    return SimpleNamespace(kernel=SimpleNamespace(q=q), engine=engine, agent_id="qa", ctx=None)


class _SnapshotEngine:
    capabilities = frozenset({"llm"})
    model = "gpt-4o"

    def describe(self):
        return describe_call(model=self.model)

    async def aexchange_snapshot(self, op: str, *, correlation_id: int = 0) -> ExchangeSnapshot:
        assert op == "LLM_CALL"
        return ExchangeSnapshot(
            messages=[
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Who is POTUS?"},
            ],
            tools=[{"type": "function", "function": {"name": "web-search"}}],
        )


async def test_llm_request_record_keeps_messages_not_pretty_print():
    q = SimpleNamespace(pending_tools_by_cid={}, pending_tool_name="", pending_tool_args={})
    rec, tracked = await request_record(
        _world(_SnapshotEngine(), q),
        InvokeEngineIo(correlation_id=1, op="LLM_CALL"),
        "",
    )
    assert rec.kind == "llm_request"
    assert tracked == ""
    assert rec.messages is not None
    assert rec.messages[0]["role"] == "system"
    assert rec.tools is not None
    assert rec.model == "gpt-4o"
    assert rec.text == ""
    assert "[system]" not in rec.text
    assert "[tools]" not in rec.text


async def test_tool_call_record_keeps_name_and_arguments():
    q = SimpleNamespace(
        pending_tools_by_cid={2: ("web-search", {"query": "current POTUS"})},
        pending_tool_name="",
        pending_tool_args={},
    )
    rec, tracked = await request_record(
        _world(None, q),
        InvokeEngineIo(correlation_id=2, op="TOOL_CALL"),
        "",
    )
    assert rec.kind == "tool_call"
    assert tracked == "web-search"
    assert rec.tool_name == "web-search"
    assert rec.tool_arguments == {"query": "current POTUS"}
    assert rec.semantics is None
    assert rec.text == ""
    assert "tool=" not in rec.text
    assert "args=" not in rec.text


async def test_tool_call_does_not_infer_skill_from_name():
    q = SimpleNamespace(
        pending_tools_by_cid={3: ("activate_skill", {"name": "answer-formatting"})},
        pending_tool_name="",
        pending_tool_args={},
    )
    rec, tracked = await request_record(
        _world(None, q),
        InvokeEngineIo(correlation_id=3, op="TOOL_CALL"),
        "",
    )
    assert tracked == "activate_skill"
    assert rec.tool_name == "activate_skill"
    assert rec.semantics is None


class _AdvertiseEngine:
    model = "gpt-4o"
    ctx = None

    def __init__(self, specs: list[dict]) -> None:
        self.tool_provider = SimpleNamespace(list_tools=lambda ctx=None: specs)


async def test_tool_call_binds_advertised_semantics():
    q = SimpleNamespace(
        pending_tools_by_cid={4: ("activate_skill", {"name": "answer-formatting"})},
        pending_tool_name="",
        pending_tool_args={},
    )
    engine = _AdvertiseEngine(
        [
            {
                "name": "activate_skill",
                "semantics": {"concept": "skill", "op": "activate", "subject_arg": "name"},
            }
        ]
    )
    rec, tracked = await request_record(
        _world(engine, q),
        InvokeEngineIo(correlation_id=4, op="TOOL_CALL"),
        "",
    )
    assert tracked == "activate_skill"
    assert rec.semantics == {
        "concept": "skill",
        "op": "activate",
        "subject": "answer-formatting",
    }


def test_engine_model_id_is_what_an_llm_engine_describes():
    llm = SimpleNamespace(capabilities=frozenset({"llm"}), describe=lambda: describe_call(model=" gpt-4o "))
    assert engine_model_id(llm) == "gpt-4o"
    assert engine_model_id(None) == ""
    assert engine_model_id(SimpleNamespace()) == ""
    assert engine_model_id(SimpleNamespace(model="gpt-4o")) == ""  # it declares nothing, so nothing is read


def test_engine_model_id_does_not_probe_a_mock():
    from unittest.mock import MagicMock

    engine = MagicMock()
    for _ in range(1000):
        assert engine_model_id(engine) == ""
    assert engine._mock_children == {}


def test_engine_manifest_is_what_an_llm_engine_describes():
    spec = {"spec": {"context_manager": "summarising"}}
    llm = SimpleNamespace(capabilities=frozenset({"llm"}), describe=lambda: describe_call(manifest=spec))
    assert engine_manifest(llm) is spec
    assert engine_manifest(None) is None
    assert engine_manifest(SimpleNamespace()) is None
