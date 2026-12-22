#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The executor conformance kit over the governance plugins that ship, and over executors that break each rule."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.governance.no_undeclared_tool import NoUndeclaredToolPlugin
from mas.library.standard.plugins.governance.retry_on_error import RetryOnErrorPlugin
from mas.library.standard.plugins.governance.sample import SampleGovernancePlugin
from mas.runtime.kernel.bus import Failed, JudgeEgress
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.testkit.contracts import bus_executor as executor

EGRESS = {
    "sample_governance": SampleGovernancePlugin,
    "retry_on_error": RetryOnErrorPlugin,
    "no_undeclared_tool": NoUndeclaredToolPlugin,
}
INGRESS = {"sample_governance": SampleGovernancePlugin, "retry_on_error": RetryOnErrorPlugin}


@pytest.mark.parametrize("name", EGRESS)
def test_an_egress_governance_plugin_is_a_conformant_executor(name: str) -> None:
    assert executor.problems(EGRESS[name], hook="egress") == []


@pytest.mark.parametrize("name", INGRESS)
def test_an_ingress_governance_plugin_is_a_conformant_executor(name: str) -> None:
    assert executor.problems(INGRESS[name], hook="ingress") == []


class Counting:
    """Answers by how many calls it has seen: two fresh copies agree, one copy asked twice does not."""

    plugin_id = "counting@v1"

    def __init__(self) -> None:
        self.n = 0

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        self.n += 1
        return (GovDecision.HITL if self.n % 2 else GovDecision.ALLOW), "counting", "by count"


class Mutating:
    plugin_id = "mutating@v1"

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        (intent.tool_arguments or {})["seen"] = True
        return GovDecision.ALLOW, "mutating", "ok"


class Hasty:
    plugin_id = "hasty@v1"

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        return "allow"


class Drifting:
    plugin_id = "drifting@v1"
    seen = 0

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        Drifting.seen += 1
        return (GovDecision.HITL if Drifting.seen % 3 else GovDecision.ALLOW), "drifting", "class counter"


def test_a_counting_plugin_is_conformant_because_it_is_compared_with_a_twin() -> None:
    assert executor.problems(Counting, hook="egress") == []


def test_the_kit_finds_a_plugin_that_rewrites_the_arguments_of_a_call() -> None:
    found = executor.problems(Mutating, hook="egress")
    assert any(p.startswith("leaves_the_command_alone") for p in found), found


def test_the_kit_finds_an_answer_outside_the_declared_set() -> None:
    found = executor.problems(Hasty, hook="egress")
    assert any(p.startswith("answers_in_the_declared_set") for p in found), found


def test_the_kit_finds_state_kept_outside_the_instance() -> None:
    Drifting.seen = 0
    found = executor.problems(Drifting, hook="egress")
    assert any(p.startswith("is_deterministic") for p in found), found


@pytest.mark.parametrize("hook", ["egress", "ingress"])
def test_the_bus_refuses_an_executor_that_answers_outside_the_set(hook: str) -> None:
    assert executor.undeclared_answer_is_refused(hook)


def test_a_raising_plugin_answers_failed_and_a_stub_replaces_an_executor() -> None:
    class Raises:
        def evaluate_egress(self, intent, *, config):  # noqa: ARG002
            raise ValueError("no")

    command = executor.egress_commands()[0]
    answer = KernelConfig(egress_governance_plugin=Raises()).bus.ask(command)
    assert isinstance(answer, Failed) and isinstance(answer.error, ValueError)
    stub = KernelConfig(executors={JudgeEgress: lambda _c, _cfg: (GovDecision.BLOCK, "stub", "stubbed")})
    assert stub.bus.ask(command) == (GovDecision.BLOCK, "stub", "stubbed")
