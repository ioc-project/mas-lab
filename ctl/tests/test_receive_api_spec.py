#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""spec.communication.receive_api is a library plugin type, validated like spec.loop."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from mas.ctl.manifest.spec_bindings import SpecBindingError, parse_receive_api, validate_agent_spec_bindings
from mas.ctl.session.receive_api import receive_from_spec
from mas.ctl.validate import validate_data

REPO_ROOT = Path(__file__).resolve().parents[2]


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


def test_when_waiting_is_validated() -> None:
    parse_receive_api({"type": "on-delegation", "params": {"when_waiting": "queue"}})
    with pytest.raises(SpecBindingError, match="when_waiting"):
        parse_receive_api({"type": "on-delegation", "params": {"when_waiting": "drop"}})


def test_the_values_of_receive_api_params_are_those_of_the_agent_schema() -> None:
    from mas.ctl.manifest.spec_bindings import _RECEIVE_PARAMS
    from mas.ctl.validate.schemas import load_schema

    receive = load_schema("agent")["properties"]["spec"]["properties"]["communication"]["properties"]["receive_api"]
    params = next(o for o in receive["oneOf"] if o.get("type") == "object")["properties"]["params"]["properties"]
    assert {key: frozenset(prop["enum"]) for key, prop in params.items()} == _RECEIVE_PARAMS


def test_the_agent_schema_refuses_a_receive_api_value_the_runtime_refuses() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "desk"},
        "spec": {"communication": {"receive_api": {"type": "inbox", "params": {"overflow": "explode"}}}},
    }
    assert not validate_data(doc, source="desk", strict=True).ok
