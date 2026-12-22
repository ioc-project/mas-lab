# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The seam where a kit watches or breaks the kernel's ask of a pattern."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.kernel import pattern
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.schema.ingress import UserInputReceived
from mas.testkit.contracts.pattern_seam import around


def test_a_wrapper_sees_the_asks_of_its_plugin_only() -> None:
    mine, other = ReactPlugin(), ReactPlugin()
    seen: list[object] = []
    with around(only=mine, handle=lambda real, plugin, *a: (seen.append(plugin), real(plugin, *a))[1]):
        RuntimeKernel(plugin=other).transition(UserInputReceived(user_turn_id="u", text="hi"))
        assert seen == []
        RuntimeKernel(plugin=mine).transition(UserInputReceived(user_turn_id="u", text="hi"))
    assert seen == [mine]


def test_the_asks_are_put_back_when_the_block_ends_even_by_an_error() -> None:
    before = (pattern.handle, pattern.evaluate, pattern.steer)
    with pytest.raises(RuntimeError), around(handle=lambda *a: None, steer=lambda *a: None, evaluate=lambda *a: None):
        assert pattern.handle is not before[0]
        raise RuntimeError("boom")
    assert (pattern.handle, pattern.evaluate, pattern.steer) == before


def test_a_wrapper_can_answer_instead_of_the_pattern() -> None:
    kernel = RuntimeKernel(plugin=ReactPlugin())
    with around(handle=lambda *a: []):
        out = kernel.transition(UserInputReceived(user_turn_id="u", text="hi"))
    assert out.egress == []


def test_only_the_asks_the_kernel_makes_can_be_wrapped() -> None:
    with pytest.raises(AttributeError), around(handle_event=lambda *a: None):
        pass
