#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The inner edge of the kernel: a command goes out as a value, an answer comes back.

The kernel asks the outside of its machines for five things: a verdict from governance, a count from accounting, an
answer from the policy tables, a check of a human answer, and a decision from the design pattern. Each one is a
command (a small immutable value) and an answer from a declared set, asked through :meth:`Bus.ask`. The bus is the
one place that knows which code answers which command, so the one place that can record, replace or check them.

What an executor may see, by command:

- governance, accounting, policy and the check of a human answer get values only (a view of the call, the
  usage); none of them is given the product state;
- the design pattern is asked through the glue of ``kernel/pattern.py``: a pattern implements ``decide`` and is given
  values (its data, the ledger, the config); it answers a decision the kernel carries out and never touches the state.

A command that can fail declares it: a governance plugin that raises or a pattern that raises answers
:class:`Failed` (the kernel's rule for it is the same as it was for the exception). The others let the exception
through, as before: the step is undone and it reaches the caller. An answer outside the declared set is a bug of the
executor and raises :class:`UndeclaredAnswer`.

A ``KernelConfig.executors`` map replaces the executor of a command type (a stub in a test, a different judge in a
harness); the answer is checked the same.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from mas.runtime.contracts.governance import EgressIntentView, IngressIntentView


class Failed(NamedTuple):
    """The answer of an executor that raised (only for a command that declares it can fail)."""

    error: BaseException


class UndeclaredAnswer(TypeError):
    """An executor answered with something its command does not declare."""


class AccountTurn(NamedTuple):
    """A user turn starts: the per-turn counters of the accounting start again. No answer."""


class AccountUsage(NamedTuple):
    """The usage a model call reported, for the call ``cid``. No answer."""

    usage: Any
    pricing: Any
    cid: int


class PolicyOffer(NamedTuple):
    """An event offered to the policy tables standing on the hooks. Answer: the strictest answer given, or ``""``."""

    hook: str
    facts: dict


class VerifyHitl(NamedTuple):
    """The plugin checks a human ALLOW. Answer: ``None`` (it stands) or a refusal ``(action, code, text)``."""

    request: Any
    event: Any


class JudgeEgress(NamedTuple):
    """Governance judges one call before it leaves. Answer: ``(GovDecision, policy name, reason)``."""

    view: EgressIntentView
    hitl_override: bool


class JudgeIngress(NamedTuple):
    """Governance judges one return before it is accepted. Answer: an ``IngressGovDecision``."""

    view: IngressIntentView
    skip_hitl: bool


class PatternHandle(NamedTuple):
    """The design pattern takes one event. Answer: the egress symbols it returns."""

    plugin: Any
    q: Any
    run: Any
    event: Any


class PatternSteer(NamedTuple):
    """The design pattern takes an operator steer. Answer: the dp state it moves to, or ``None``."""

    plugin: Any
    q: Any
    event: Any


class PatternEvaluate(NamedTuple):
    """The design pattern evaluates the ledger. Answer: the egress symbols it returns."""

    plugin: Any
    q: Any
    run: Any


class _Spec(NamedTuple):
    run: Callable[[Any, Any], Any]
    ok: Callable[[Any], bool]
    failable: bool


def _verdict(answer: Any) -> bool:
    return isinstance(answer, tuple) and len(answer) == 3


def _ingress_decision(answer: Any) -> bool:
    from mas.runtime.contracts.governance import IngressGovDecision

    return isinstance(answer, IngressGovDecision)


def _dp_state_or_none(answer: Any) -> bool:
    from mas.runtime.kernel.types import DpState

    return answer is None or isinstance(answer, DpState)


def _accounting(name: str) -> Callable[[Any, Any], Any]:
    def run(command: Any, config: Any) -> None:
        from mas.runtime.state import accounting

        if name == "turn":
            accounting.start_turn_accounting(config)
        else:
            accounting.record_usage(config, command.usage, command.pricing, cid=command.cid)

    return run


def _offer(command: PolicyOffer, config: Any) -> str:
    return config.policies.offer(command.hook, command.facts)


def _verify(command: VerifyHitl, config: Any) -> Any:
    return config.judge.check_hitl_answer(command.request, command.event)


def _judge_egress(command: JudgeEgress, config: Any) -> Any:
    return config.judge.judge_egress(command.view, hitl_approved=command.hitl_override)


def _judge_ingress(command: JudgeIngress, config: Any) -> Any:
    return config.judge.judge_ingress(command.view, skip_hitl=command.skip_hitl)


def _handle(command: PatternHandle, config: Any) -> Any:
    from mas.runtime.kernel import pattern  # at first use: the kernel imports this module

    return pattern.handle(command.plugin, command.q, command.run, command.event, config)


def _steer(command: PatternSteer, config: Any) -> Any:
    from mas.runtime.kernel import pattern

    return pattern.steer(command.plugin, command.q, command.event, config)


def _evaluate(command: PatternEvaluate, config: Any) -> Any:
    from mas.runtime.kernel import pattern

    return pattern.evaluate(command.plugin, command.q, command.run, config)


_SPECS: dict[type, _Spec] = {
    AccountTurn: _Spec(_accounting("turn"), lambda a: a is None, False),
    AccountUsage: _Spec(_accounting("usage"), lambda a: a is None, False),
    PolicyOffer: _Spec(_offer, lambda a: isinstance(a, str), False),
    VerifyHitl: _Spec(_verify, lambda a: a is None or _verdict(a), False),
    JudgeEgress: _Spec(_judge_egress, _verdict, True),
    JudgeIngress: _Spec(_judge_ingress, _ingress_decision, True),
    PatternHandle: _Spec(_handle, lambda a: isinstance(a, list | tuple), True),
    PatternSteer: _Spec(_steer, _dp_state_or_none, False),
    PatternEvaluate: _Spec(_evaluate, lambda a: isinstance(a, list | tuple), False),
}
COMMANDS = tuple(_SPECS)


class Bus:
    """Asks the executor of a command for its answer. One per kernel configuration (``KernelConfig.bus``)."""

    __slots__ = ("config", "_over")

    def __init__(self, config: Any) -> None:
        self.config = config
        self._over = getattr(config, "executors", None) or None

    def ask(self, command: Any) -> Any:
        """The answer of the executor of ``command``: a value of the set the command declares, or :class:`Failed`."""
        kind = type(command)
        spec = _SPECS[kind]
        run = spec.run if self._over is None else self._over.get(kind, spec.run)
        if spec.failable:
            try:
                answer = run(command, self.config)
            except Exception as exc:  # noqa: BLE001 - the executor is a plugin: whatever it raises is its failure
                return Failed(exc)
        else:
            answer = run(command, self.config)
        if not spec.ok(answer):
            raise UndeclaredAnswer(
                f"{kind.__name__} was answered with {type(answer).__name__}, which it does not declare"
            )
        return answer
