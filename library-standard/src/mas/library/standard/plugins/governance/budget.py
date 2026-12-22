#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Call ceilings as a governance plugin: read native accounting, stop the run at the cap."""

from __future__ import annotations

import time

from mas.library.standard.lib.limits import number_limit
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.contracts.governance_judge import Verdict
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.reliability.tables import step
from mas.runtime.state.accounting import ACCOUNTING_MAP

PLUGIN_ID = "budget"
_NONE = float("inf")  # a ceiling nobody set


def _limit(name: str, raw: object) -> float | None:
    return number_limit("budget", name, raw, allow_zero=True)


def _ceiling(name: str, raw: object) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f"budget.{name} must be an integer >= 0, got {raw!r}")
    return raw


_RESPOND_TEXT = {
    "LLM_CALL": "Budget exceeded: max LLM calls reached.",
    "TOOL_CALL": "Budget exceeded: max tool calls reached.",
}
_RESPOND_TEXT_USAGE = "Budget exceeded: max tokens or cost reached."
_RESPOND_INTERNAL_USAGE = "LLM budget exceeded (max_tokens or max_cost_usd)"
_RESPOND_TEXT_SESSION = "Budget exceeded: session time limit reached."
_RESPOND_INTERNAL_SESSION = "LLM call refused: session time limit reached (max_session_s)"
# The typed reason of a session that ran out of time: it opens the governance decision's reason.
SESSION_DEADLINE = "session-limit:time"
_RESPOND_INTERNAL_TEXT = "LLM call budget exceeded (spec.budget.max_llm_calls)"


class BudgetPlugin:
    """Stop a run once it has issued ``max_llm_calls`` LLM calls or ``max_tool_calls`` tool calls, or used
    ``max_tokens`` tokens or ``max_cost_usd`` dollars, or once the session has run ``max_session_s`` seconds.

    A field left unset has no limit. Tokens and cost are what the model calls reported so far (the kernel
    adds them when a reply is accepted), so the call that crosses the limit completes and the next LLM
    call is the one refused. The cost counts calls whose model has a known price; once a call of an
    unknown price has run, a ``max_cost_usd`` limit cannot be checked and refuses the next call.
    The session clock starts when the plugin is built (the session's governance is built at its start;
    a run restored from a checkpoint starts a new clock) and is read at each LLM or tool call: a call in
    flight is not interrupted, every later one is refused with a reason that starts ``session-limit:time``.
    Counts come from the kernel accounting map; the plugin keeps none. A call already counted (the same
    operation and correlation id, judged again after a human approval) passes. The plugin passes every other operation.

    ``on_exceeded`` says what the run does at the ceiling. ``terminate`` (default) ends the run with
    the reason ``budget exceeded: N of M ... used``. ``respond`` is what the Agent ``spec.budget``
    always did: the call is not made, the client is answered ``Budget exceeded: max LLM calls
    reached.`` (or ``... max tool calls reached.``) and the run goes on, so every later turn gets
    the same answer. ``spec.budget`` is turned into a ``respond`` entry at load.
    """

    plugin_id = "budget@v1"
    # The settings that cap the number of calls (the testkit makes a plugin of n calls from them), and the settings
    # that limit a quantity measured outside the plugin (tokens, cost, session time).
    CALL_CEILING_PARAMS = ("max_llm_calls", "max_tool_calls")
    MEASURED_LIMITS = ("max_tokens", "max_cost_usd", "max_session_s")

    def __init__(
        self,
        max_llm_calls: int | None = None,
        max_tool_calls: int | None = None,
        max_tokens: int | None = None,
        max_cost_usd: float | None = None,
        max_session_s: float | None = None,
        on_exceeded: str = "terminate",
    ) -> None:
        self.max_llm_calls = _ceiling("max_llm_calls", max_llm_calls)
        self.max_tool_calls = _ceiling("max_tool_calls", max_tool_calls)
        self.max_tokens = _ceiling("max_tokens", max_tokens)
        self.max_cost_usd = _limit("max_cost_usd", max_cost_usd)
        self.max_session_s = _limit("max_session_s", max_session_s)
        self._clock = time.monotonic  # replaced by tests
        self._started = self._clock()
        if on_exceeded not in {"terminate", "respond"}:
            raise ValueError(f"budget.on_exceeded must be 'terminate' or 'respond', got {on_exceeded!r}")
        self.on_exceeded = on_exceeded

    def _cap(self, op: str) -> tuple[int | None, str] | None:
        if op == "LLM_CALL":
            return self.max_llm_calls, "LLM calls"
        if op == "TOOL_CALL":
            return self.max_tool_calls, "tool calls"
        return None

    def admission_refusal(
        self, op: str, cid: int | None, *, config: KernelConfig, internal: bool = False
    ) -> str | None:
        """The reason one more call of *op* is over the ceiling, or ``None``. A call counted under *cid* is not.

        Which ceiling is reached first is the table ``budget.machine.yaml``; this reads the numbers (the accounting
        map and the session clock), and words the refusal."""
        slot = self._cap(op)
        if slot is None:
            return None
        accounting = config.state.view(ACCOUNTING_MAP)
        if cid is not None and (op, cid) in accounting.seen:
            return None
        agent = config.agent_id
        cap, label = slot
        usage = op == "LLM_CALL"
        used_tokens = (
            int(accounting.usage.get((agent, "total_tokens"), 0)) if usage and self.max_tokens is not None else 0
        )
        spent = float(accounting.usage.get((agent, "cost_usd"), 0)) if usage and self.max_cost_usd is not None else 0.0
        unpriced = (
            int(accounting.usage.get((agent, "unpriced_calls"), 0)) if usage and self.max_cost_usd is not None else 0
        )
        used = int(accounting.calls.get((agent, op), 0))
        elapsed = self._clock() - self._started if self.max_session_s is not None else 0.0
        out = step(
            "budget",
            "idle",
            "admit",
            elapsed,
            _NONE if self.max_session_s is None else self.max_session_s,
            used_tokens,
            _NONE if not usage or self.max_tokens is None else self.max_tokens,
            unpriced,
            spent,
            _NONE if not usage or self.max_cost_usd is None else self.max_cost_usd,
            used,
            _NONE if cap is None else cap,
        )[1]
        if out == "ok":
            return None
        respond = self.on_exceeded == "respond"
        if out == "session":
            if respond:
                return _RESPOND_INTERNAL_SESSION if internal else _RESPOND_TEXT_SESSION
            return f"{SESSION_DEADLINE}: the session reached its time limit of {self.max_session_s:g} s"
        if out in ("tokens", "unpriced", "cost"):
            if respond:
                return _RESPOND_INTERNAL_USAGE if internal else _RESPOND_TEXT_USAGE
            if out == "tokens":
                return f"budget exceeded: {used_tokens} of {self.max_tokens} tokens used"
            if out == "unpriced":
                return (
                    f"budget cannot check max_cost_usd: {unpriced} LLM calls had no known price "
                    "(set the model pricing, or drop max_cost_usd)"
                )
            return f"budget exceeded: ${spent:.4f} of ${self.max_cost_usd:.4f} used"
        if respond:
            return _RESPOND_INTERNAL_TEXT if internal else _RESPOND_TEXT[op]
        return f"budget exceeded: {used} of {cap} {label} used"

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig):
        slot = self._cap(intent.op)
        if slot is None:
            return GovDecision.ALLOW, PLUGIN_ID, "not an LLM or tool call"
        if self.on_exceeded == "respond":
            return GovDecision.ALLOW, PLUGIN_ID, "the engine answers a call over the ceiling"
        if (intent.op, intent.correlation_id) in config.state.view(ACCOUNTING_MAP).seen:
            return GovDecision.ALLOW, PLUGIN_ID, "this call was already counted"
        refusal = self.admission_refusal(intent.op, intent.correlation_id, config=config)
        if refusal is not None:
            # A ceiling's refusal is what the client is told; any other plugin's reason stays in the event.
            return Verdict(GovDecision.TERMINATE, PLUGIN_ID, refusal, client_text=True)
        return GovDecision.ALLOW, PLUGIN_ID, f"{slot[1]} within budget"
