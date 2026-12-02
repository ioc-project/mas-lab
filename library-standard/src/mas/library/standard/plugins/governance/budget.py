#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Call ceilings as a governance plugin: read native accounting, stop the run at the cap."""

from __future__ import annotations

from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.state.accounting import ACCOUNTING_MAP

PLUGIN_ID = "budget"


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
_RESPOND_INTERNAL_TEXT = "LLM call budget exceeded (spec.budget.max_llm_calls)"


class BudgetPlugin:
    """Stop a run once it has issued ``max_llm_calls`` LLM calls or ``max_tool_calls`` tool calls.

    A field left unset has no limit. Counts come from the kernel accounting map; the plugin keeps
    none. A call already counted (the same operation and correlation id, judged again after a human
    approval) passes. The plugin passes every other operation.

    ``on_exceeded`` says what the run does at the ceiling. ``terminate`` (default) ends the run with
    the reason ``budget exceeded: N of M ... used``. ``respond`` is what the Agent ``spec.budget``
    always did: the call is not made, the client is answered ``Budget exceeded: max LLM calls
    reached.`` (or ``... max tool calls reached.``) and the run goes on, so every later turn gets
    the same answer. ``spec.budget`` is turned into a ``respond`` entry at load.
    """

    plugin_id = "budget@v1"

    def __init__(
        self,
        max_llm_calls: int | None = None,
        max_tool_calls: int | None = None,
        on_exceeded: str = "terminate",
    ) -> None:
        self.max_llm_calls = _ceiling("max_llm_calls", max_llm_calls)
        self.max_tool_calls = _ceiling("max_tool_calls", max_tool_calls)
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
        """The reason one more call of *op* is over the ceiling, or ``None``. A call counted under *cid* is not."""
        slot = self._cap(op)
        if slot is None or slot[0] is None:
            return None
        cap, label = slot
        accounting = config.state.view(ACCOUNTING_MAP)
        if cid is not None and (op, cid) in accounting.seen:
            return None
        used = int(accounting.calls.get((config.agent_id, op), 0))
        if used < cap:
            return None
        if self.on_exceeded == "respond":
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
            return GovDecision.TERMINATE, PLUGIN_ID, refusal
        return GovDecision.ALLOW, PLUGIN_ID, f"{slot[1]} within budget"
