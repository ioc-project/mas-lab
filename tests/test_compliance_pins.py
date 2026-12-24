#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

from compliance.pins import load_pins, pin_named


def test_pins_yaml_has_the_suites_this_branch_tracks() -> None:
    names = {item.name for item in load_pins()}
    assert {"mcp-conformance", "mcp-spec", "a2a-tck", "a2a-spec", "mcp-skills-extension", "agent-skills"} <= names
    assert pin_named("mcp-conformance").kind == "npm"
    assert pin_named("a2a-tck").pinned
    assert Path("compliance/pins.yaml").is_file()
