# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The documented transport-observability examples parse (one of them switches the A2A protocol off)."""

from __future__ import annotations

from pathlib import Path

import yaml
from mas.runtime.spec.obs import parse_obs_spec


def test_schema_examples_parse() -> None:
    root = Path(__file__).resolve().parents[2] / "docs" / "schemas" / "examples" / "controls"
    off = parse_obs_spec(
        yaml.safe_load((root / "observability-transport-a2a-off.yaml").read_text())["spec"]["observability"]
    )
    assert off.transport.present is True
    assert off.transport.for_protocol("a2a").enabled is False
    assert off.transport.defaults.otel_projection == "none"
    native_only = parse_obs_spec(
        yaml.safe_load((root / "observability-transport-native-only.yaml").read_text())["spec"]["observability"]
    )
    assert native_only.transport.present is True
    assert native_only.transport.defaults.otel_projection == "none"
    assert "native" in native_only.plugins or "mas.observability.native" in native_only.plugins
