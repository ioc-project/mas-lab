#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""spec.communication.receive_api is a library plugin type, validated like spec.loop."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from mas.ctl.manifest.spec_bindings import SpecBindingError, parse_receive_api, validate_agent_spec_bindings
from mas.ctl.session.receive_api import receive_binding, receive_from_spec
from mas.ctl.validate import validate_data
from mas.runtime.harness.catalog import BOUNDARY_SLOTS, LIBRARY_TYPES, classify_plugin_type

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_receive_api_is_a_library_type_not_a_boundary_slot() -> None:
    assert "receive_api" in LIBRARY_TYPES
    assert "receive_api" not in BOUNDARY_SLOTS
    assert classify_plugin_type("receive_api") == "library"


def test_absent_receive_api_is_on_delegation() -> None:
    from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation

    assert receive_binding({"spec": {"description": "x"}}) is None
    plugin = receive_from_spec({"spec": {"description": "x"}})
    assert isinstance(plugin, OnDelegation)
    assert plugin.plugin_id == "on-delegation"
    assert plugin.when_busy == "queue"
    validate_agent_spec_bindings({"description": "x"})


def test_spec_receive_api_is_validated() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "desk"},
        "spec": {"description": "x", "communication": {"receive_api": "inbox"}},
    }
    assert validate_data(doc, kind="agent", strict=True, resolve_refs=False).ok
    validate_agent_spec_bindings(doc["spec"])
    parse_receive_api("on-delegation")
    parse_receive_api({"type": "inbox", "params": {"when_busy": "queue"}})
    with pytest.raises(SpecBindingError, match="not a registered receive API plugin"):
        parse_receive_api("no-such")
    extra = {**doc, "spec": {**doc["spec"], "communication": {"receive_api": {"type": "inbox", "extra": 1}}}}
    assert not validate_data(extra, kind="agent", strict=True, resolve_refs=False).ok
    with pytest.raises(SpecBindingError, match="when_busy"):
        parse_receive_api({"type": "inbox", "params": {"when_busy": "nope"}})
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    named = receive_from_spec({"spec": {"communication": {"receive_api": "inbox"}}})
    assert isinstance(named, Inbox)
    with pytest.raises(SpecBindingError, match="when_busy"):
        parse_receive_api({"type": "tool", "params": {"when_busy": "busy"}})


def test_a_tutorial_agent_without_receive_api_still_validates() -> None:
    doc = yaml.safe_load((REPO_ROOT / "docs/tutorials/01-building-an-agent/agent.yaml").read_text())
    assert "receive_api" not in ((doc.get("spec") or {}).get("communication") or {})
    assert validate_data(doc, kind="agent", strict=True, resolve_refs=False).ok
    validate_agent_spec_bindings(doc["spec"])
    plugin = receive_from_spec(doc)
    from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation

    assert isinstance(plugin, OnDelegation)
    assert plugin.plugin_id == "on-delegation"
    assert plugin.when_busy == "queue"


def test_a_tutorial_mas_without_receive_api_still_validates() -> None:
    doc = yaml.safe_load((REPO_ROOT / "docs/tutorials/02-creating-a-mas/mas.yaml").read_text())
    assert validate_data(doc, kind="mas", strict=True, resolve_refs=False).ok
    for row in ((doc.get("spec") or {}).get("agency") or {}).get("agents") or []:
        if isinstance(row, dict):
            assert "receive_api" not in row


def test_the_binding_is_filled_from_the_named_plugin_and_read_back() -> None:
    from mas.ctl.session.receive_api import fill_receive_binding, receive_binding, receive_plugin_class

    assert fill_receive_binding(None) == {"type": "on-delegation", "params": {"when_busy": "queue"}}
    assert fill_receive_binding("inbox")["type"] == "inbox"
    assert fill_receive_binding({"type": "tool"})["params"]["when_busy"] == "queue"
    assert receive_plugin_class("no-such") is None
    assert receive_plugin_class("priority").__name__ == "Priority"
    assert receive_binding({"spec": {}}) is None
    named = receive_binding({"spec": {"communication": {"receive_api": "inbox"}}})
    assert named is not None and named["type"] == "inbox"


def test_when_waiting_is_validated() -> None:
    parse_receive_api({"type": "on-delegation", "params": {"when_waiting": "queue"}})
    with pytest.raises(SpecBindingError, match="when_waiting"):
        parse_receive_api({"type": "on-delegation", "params": {"when_waiting": "drop"}})
