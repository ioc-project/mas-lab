#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``FixtureRecordsTool``: seeded reads, writes seen by later reads, isolation and the checkpoint."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.lib.fixture_records import FixtureRecordsTool
from mas.library.standard.plugins.tools.local import LocalToolProvider
from mas.runtime.kernel.config import KernelConfig

SEED = {"by_tool": {"notes": {"records": {"note": {"n1": {"text": "first", "pinned": True}}}}}}


class Notes(FixtureRecordsTool):
    plugin_id = "notes"

    def list_tools(self, **_: Any) -> list[dict[str, Any]]:
        schema = {"type": "object", "properties": {"id": {"type": "string"}, "text": {"type": "string"}}}
        return [
            {"name": "get_note", "description": "Read a note.", "parameters": schema},
            {"name": "save_note", "description": "Replace a note's text.", "parameters": schema},
        ]

    def call_tool(self, tool_name: str, arguments: dict[str, Any], *, ctx: Any = None, **_: Any) -> Any:
        note = self.record(ctx, "note", arguments["id"])
        if tool_name == "save_note":
            note["text"] = arguments["text"]
            return "saved"
        return dict(note)


def ctx(fixtures: Any = SEED) -> Any:
    return SimpleNamespace(tool_fixtures=fixtures)


def test_a_seeded_record_is_read() -> None:
    assert Notes().call_tool("get_note", {"id": "n1"}, ctx=ctx()) == {"text": "first", "pinned": True}


def test_a_write_is_seen_by_the_next_read() -> None:
    tool = Notes()
    tool.call_tool("save_note", {"id": "n1", "text": "second"}, ctx=ctx())
    assert tool.call_tool("get_note", {"id": "n1"}, ctx=ctx())["text"] == "second"


def test_an_unknown_record_is_a_lookup_error() -> None:
    with pytest.raises(LookupError, match="No note record 'n9'"):
        Notes().call_tool("get_note", {"id": "n9"}, ctx=ctx())


def test_a_run_without_a_seed_starts_empty() -> None:
    tool = Notes()
    assert tool.table(ctx(None), "note") == {}
    assert tool.table(ctx({"by_tool": {"*": {"records": {"note": {"n2": {}}}}}}), "note") == {}  # seeded once


def test_the_shared_seed_key_reaches_a_tool_without_its_own() -> None:
    shared = {"by_tool": {"*": {"records": {"note": {"n2": {"text": "shared"}}}}}}
    assert Notes().call_tool("get_note", {"id": "n2"}, ctx=ctx(shared))["text"] == "shared"


def test_a_malformed_seed_is_refused() -> None:
    with pytest.raises(TypeError, match="records"):
        Notes().table(ctx({"by_tool": {"notes": {"records": ["n1"]}}}), "note")


def test_a_nested_field_is_refused() -> None:
    nested = {"by_tool": {"notes": {"records": {"note": {"n1": {"tags": ["a"]}}}}}}
    with pytest.raises(TypeError, match="field 'tags'"):
        Notes().table(ctx(nested), "note")


def test_two_runs_and_the_seed_do_not_share_records() -> None:
    first, second = Notes(), Notes()
    first.call_tool("save_note", {"id": "n1", "text": "mine"}, ctx=ctx())
    assert second.call_tool("get_note", {"id": "n1"}, ctx=ctx())["text"] == "first"
    assert SEED["by_tool"]["notes"]["records"]["note"]["n1"]["text"] == "first"


def test_the_records_travel_in_a_checkpoint_and_are_not_seeded_again() -> None:
    config = KernelConfig(agent_id="desk")
    tool = Notes()
    tool.declare_into(config.state, kind="tool", agent_id="desk", instance="notes")
    tool.call_tool("save_note", {"id": "n1", "text": "second"}, ctx=ctx())
    blob = config.state.snapshot()

    other_config = KernelConfig(agent_id="desk")
    other = Notes()
    other.declare_into(other_config.state, kind="tool", agent_id="desk", instance="notes")
    other_config.state.restore(blob, in_process=False)
    assert other.call_tool("get_note", {"id": "n1"}, ctx=ctx())["text"] == "second"


def test_a_write_survives_when_each_call_gets_a_copy_of_the_fixtures() -> None:
    provider = LocalToolProvider()
    provider._add_instance(Notes(), {"name": "notes"})
    provider.call_tool("save_note", {"id": "n1", "text": "second"}, ctx=ctx())
    assert provider.call_tool("get_note", {"id": "n1"}, ctx=ctx())["text"] == "second"
