#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""spec.activation is a library plugin type, validated like spec.loop."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from mas.ctl.manifest.spec_bindings import SpecBindingError, parse_activation, validate_agent_spec_bindings
from mas.ctl.session.activation import activation_binding, activation_from_spec
from mas.ctl.validate import validate_data
from mas.runtime.harness.catalog import BOUNDARY_SLOTS, LIBRARY_TYPES, classify_plugin_type

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_activation_is_a_library_type_not_a_boundary_slot() -> None:
    assert "activation" in LIBRARY_TYPES
    assert "activation" not in BOUNDARY_SLOTS
    assert classify_plugin_type("activation") == "library"


def test_absent_activation_is_on_delegation() -> None:
    from mas.library.standard.plugins.activation.on_delegation import OnDelegation

    assert activation_binding({"spec": {"description": "x"}}) is None
    plugin = activation_from_spec({"spec": {"description": "x"}})
    assert isinstance(plugin, OnDelegation)
    assert plugin.plugin_id == "on-delegation"
    assert plugin.when_busy == "queue"
    validate_agent_spec_bindings({"description": "x"})


def test_spec_activation_is_validated() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "desk"},
        "spec": {"description": "x", "activation": "inbox"},
    }
    assert validate_data(doc, kind="agent", strict=True, resolve_refs=False).ok
    validate_agent_spec_bindings(doc["spec"])
    parse_activation("on-delegation")
    parse_activation({"type": "inbox", "params": {"when_busy": "queue"}})
    with pytest.raises(SpecBindingError, match="not a registered activation"):
        parse_activation("no-such")
    with pytest.raises(SpecBindingError, match="unknown"):
        parse_activation({"type": "inbox", "extra": 1})
    with pytest.raises(SpecBindingError, match="when_busy"):
        parse_activation({"type": "inbox", "params": {"when_busy": "nope"}})
    from mas.library.standard.plugins.activation.inbox import Inbox

    named = activation_from_spec({"spec": {"activation": "inbox"}})
    assert isinstance(named, Inbox)
    with pytest.raises(SpecBindingError, match="when_busy"):
        parse_activation({"type": "tool", "params": {"when_busy": "busy"}})


def test_a_tutorial_agent_without_activation_still_validates() -> None:
    doc = yaml.safe_load((REPO_ROOT / "docs/tutorials/01-building-an-agent/agent.yaml").read_text())
    assert "activation" not in (doc.get("spec") or {})
    assert validate_data(doc, kind="agent", strict=True, resolve_refs=False).ok
    validate_agent_spec_bindings(doc["spec"])
    plugin = activation_from_spec(doc)
    from mas.library.standard.plugins.activation.on_delegation import OnDelegation

    assert isinstance(plugin, OnDelegation)
    assert plugin.plugin_id == "on-delegation"
    assert plugin.when_busy == "queue"


def test_a_tutorial_mas_without_activation_still_validates() -> None:
    doc = yaml.safe_load((REPO_ROOT / "docs/tutorials/02-creating-a-mas/mas.yaml").read_text())
    assert validate_data(doc, kind="mas", strict=True, resolve_refs=False).ok
    for row in ((doc.get("spec") or {}).get("agency") or {}).get("agents") or []:
        if isinstance(row, dict):
            assert "activation" not in row
