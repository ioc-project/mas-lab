# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The A2A SDK's own OTel instrumentation stays off unless the user opts in; the runtime keeps the flag in its scrubbed
environment because the plugin declares it."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from library_ioa.plugins.a2a.otel_pin import A2A_SDK_OTEL_FLAG, pin_a2a_sdk_otel_off
from mas.runtime import envkeys


def test_pin_defaults_the_flag_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(A2A_SDK_OTEL_FLAG, raising=False)
    pin_a2a_sdk_otel_off()
    assert os.environ[A2A_SDK_OTEL_FLAG] == "false"


def test_pin_respects_explicit_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(A2A_SDK_OTEL_FLAG, "true")
    pin_a2a_sdk_otel_off()
    assert os.environ[A2A_SDK_OTEL_FLAG] == "true"


def test_the_plugin_declares_the_flag_to_the_runtime() -> None:
    assert A2A_SDK_OTEL_FLAG in envkeys.declared_process_keep()
    assert A2A_SDK_OTEL_FLAG not in envkeys.DECLARED_KEYS


def test_importing_library_ioa_pins_the_flag_before_a2a_is_imported() -> None:
    env = dict(os.environ)
    env.pop(A2A_SDK_OTEL_FLAG, None)
    code = (
        "import os, sys; import library_ioa; "
        f"print(os.environ[{A2A_SDK_OTEL_FLAG!r}], 'a2a.utils.telemetry' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, env=env, text=True)
    assert out.stdout.split() == ["false", "False"]
