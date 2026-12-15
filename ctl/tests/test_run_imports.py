#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A scenario naming a plugin whose library is not installed is refused before any run starts."""

from __future__ import annotations

import pytest
from mas.ctl.run_imports import check_plugins_available
from mas.runtime.registry import PluginRegistry
from mas.runtime.registry.bootstrap import register_plugin


class _Present:
    pass


def _registry() -> PluginRegistry:
    reg = PluginRegistry()
    register_plugin(reg, "urn:mas:plugin:design_pattern:present", _Present, shortcuts=["present"])
    register_plugin(reg, "urn:mas:plugin:design_pattern:absent", _Present, shortcuts=["absent"])
    for variant in reg._entries["urn:mas:plugin:design_pattern:absent"].variants.values():
        variant.module = "mas_lab_test_absent_library.plugins"
    return reg


def test_a_scenario_naming_an_uninstalled_plugin_is_refused_with_its_name():
    docs = {
        "star": {"spec": {"design_pattern": {"type": "present"}}},
        "concord": {"spec": {"design_pattern": {"type": "absent"}}},
    }
    with pytest.raises(ValueError) as info:
        check_plugins_available(docs, _registry())
    message = str(info.value)
    assert "concord" in message and "mas_lab_test_absent_library" in message
    assert "star" not in message.replace("not installed", "")


def test_installed_plugins_pass():
    check_plugins_available({"star": {"spec": {"design_pattern": {"type": "present"}}}}, _registry())


def test_a_name_in_free_text_or_a_tag_is_not_a_reference():
    doc = {"metadata": {"description": "absent", "tags": ["absent"]}, "spec": {"prompt": "absent", "id": "absent"}}
    check_plugins_available({"star": doc}, _registry())
