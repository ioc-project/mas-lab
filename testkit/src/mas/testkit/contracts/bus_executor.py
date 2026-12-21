#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The bus executor conformance kit: what the kernel's bus asks of the code that answers one of its commands.

(Not the benchmark ``executor`` kind, which runs a whole run: this one is about the commands of ``kernel/bus.py``.)

The kernel does not call a governance plugin, the accounting or a policy table: it asks the bus a command and takes
the answer. An executor is conformant when, over a grid of commands:

- ``answers_in_the_declared_set``: every answer is a value the command declares (a verdict of three parts with a
  ``GovDecision``, an ``IngressGovDecision``) or ``Failed``; nothing else, whatever the call;
- ``leaves_the_command_alone``: the command is the same value after the ask as before (a view of a call is never
  rewritten, the arguments of a tool call included);
- ``is_deterministic``: two fresh executors given the same commands in the same order give the same answers (an
  executor may count calls, so it is compared with a twin, not with itself later);
- ``a_raising_plugin_answers_failed``: a plugin that raises gives ``Failed`` carrying the exception, and the bus does
  not raise.

An executor is given only the command, so a plugin cannot read the product state through it: there is nothing to
read. ``problems`` returns what is wrong, as text; a pytest test asserts it is empty for each plugin.
"""

from __future__ import annotations

import copy
import itertools
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from mas.runtime.boundary.gov.ingress_chain import RegisteredIngressPlugin
from mas.runtime.boundary.gov.ingress_plugin import IngressGovDecision, IngressIntentView
from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.kernel.bus import Failed, JudgeEgress, JudgeIngress, UndeclaredAnswer
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.governance import GovIngressProfile


def egress_commands() -> list[JudgeEgress]:
    """A grid of calls: a model call and a tool call, plain and destructive, with and without a prior human answer."""
    out = []
    for op, tool, destructive, override in itertools.product(
        ("LLM_CALL", "TOOL_CALL"), ("lookup", "delete_all"), (False, True), (False, True)
    ):
        view = EgressIntentView(
            op=op,
            destructive=destructive,
            correlation_id=1,
            tool_name=tool if op == "TOOL_CALL" else "",
            tool_arguments={"path": "/tmp/x", "n": [1, 2]} if op == "TOOL_CALL" else {},
            offered_tools=("lookup",),
        )
        out.append(JudgeEgress(view, override))
    return out


def ingress_commands() -> list[JudgeIngress]:
    """A grid of returns: a model text, a tool result and an error of each failure class, held or not."""
    out = []
    for kind, failure, retries, skip in itertools.product(
        ("MODEL_TEXT", "TOOL_RESULT", "ERROR"), ("", "transient", "fatal"), (0, 2), (False, True)
    ):
        out.append(
            JudgeIngress(
                IngressIntentView(
                    response_kind=kind,
                    error_text="boom" if kind == "ERROR" else "",
                    retry_count=retries,
                    max_retries=2,
                    profile=GovIngressProfile.PERMISSIVE,
                    failure_class=failure,
                ),
                skip,
            )
        )
    return out


def _egress_config(make: Callable[[], Any]) -> KernelConfig:
    return KernelConfig(egress_governance_plugin=make(), hitl_on_tool=False)


def _ingress_config(make: Callable[[], Any]) -> KernelConfig:
    return KernelConfig(ingress_governance_plugins=(RegisteredIngressPlugin(plugin=make()),))


def _in_set(command: Any, answer: Any) -> str | None:
    if isinstance(answer, Failed):
        return None
    if isinstance(command, JudgeEgress):
        ok = isinstance(answer, tuple) and len(answer) == 3 and isinstance(answer[0], GovDecision)
        return None if ok else f"answered {answer!r}, not (GovDecision, policy name, reason)"
    return None if isinstance(answer, IngressGovDecision) else f"answered {answer!r}, not an IngressGovDecision"


def _asked(config: KernelConfig, commands: list) -> list[Any]:
    answers = []
    for command in commands:
        try:
            answers.append(config.bus.ask(copy.deepcopy(command)))
        except UndeclaredAnswer as exc:
            answers.append(f"undeclared: {exc}")
    return answers


class _Raising:
    """A governance plugin that raises on the hook asked."""

    plugin_id = "raising@v1"

    def evaluate_egress(self, intent: Any, *, config: Any) -> Any:
        raise RuntimeError("plugin failure")

    def evaluate_ingress(self, intent: Any, *, config: Any) -> Any:
        raise RuntimeError("plugin failure")


def problems(make_plugin: Callable[[], Any], *, hook: str) -> list[str]:
    """What is wrong with the ``hook`` (``"egress"`` or ``"ingress"``) executor when the plugin is ``make_plugin()``."""
    egress = hook == "egress"
    commands: list = egress_commands() if egress else ingress_commands()
    build = _egress_config if egress else _ingress_config
    found: list[str] = []

    twin_a, twin_b = _asked(build(make_plugin), commands), _asked(build(make_plugin), commands)
    for command, answer in zip(commands, twin_a, strict=True):
        if isinstance(answer, str):  # the bus refused it: undeclared
            found.append(f"answers_in_the_declared_set: {type(command).__name__} {answer}")
            break
        if (why := _in_set(command, answer)) is not None:
            found.append(f"answers_in_the_declared_set: {type(command).__name__} {why}")
            break
    if twin_a != twin_b:
        found.append("is_deterministic: two fresh executors answered the same commands differently")

    config = build(make_plugin)
    for command in commands:
        before = copy.deepcopy(command)
        try:
            config.bus.ask(command)
        except UndeclaredAnswer:
            break  # already reported
        if command != before:
            found.append(f"leaves_the_command_alone: {type(command).__name__} changed by the ask")
            break

    failing = _asked(build(_Raising), commands[:1])[0]
    if not (isinstance(failing, Failed) and isinstance(failing.error, RuntimeError)):
        found.append("a_raising_plugin_answers_failed: the ask did not answer Failed with the plugin's exception")
    return found


def undeclared_answer_is_refused(hook: str = "egress") -> bool:
    """An executor that answers outside the declared set is a bug the bus refuses (``UndeclaredAnswer``)."""
    egress = hook == "egress"
    command = (egress_commands() if egress else ingress_commands())[0]
    config = replace(KernelConfig(), executors={type(command): lambda _command, _config: "not an answer"})
    try:
        config.bus.ask(command)
    except UndeclaredAnswer:
        return True
    return False
