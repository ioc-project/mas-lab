#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Parallel fan-out deterministic design pattern."""

from __future__ import annotations

from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.parallel_tools import schedule_parallel_tools_egress
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol
from mas.runtime.schema.ingress import ToolCallSpec

from .base import _DeterministicBase, _TurnState
from .utils import dispatch_parallel


class DeterministicParallelPlugin(_DeterministicBase):
    """Parallel fan-out: all agents get the same task; the replies are concatenated, labelled by agent.

    With ``design_pattern.params.group: <name>`` the task is sent once to that group through ``send``, and the
    sender's communication pattern for the group (``communication.address``, or ``params.address`` which mas-ctl
    copies there: ``all`` or ``round_robin``) decides which members receive it. The reply is the group's reply.
    """

    plugin_id = "deterministic_parallel@v1"
    mode = "parallel"

    @staticmethod
    def _group(config: KernelConfig) -> str:
        spec = getattr(config, "agent_spec", None)
        binding = spec.get("design_pattern") if isinstance(spec, dict) else None
        params = binding.get("params") if isinstance(binding, dict) else None
        group = params.get("group") if isinstance(params, dict) else None
        return group.strip() if isinstance(group, str) else ""

    def _participants_from_spec(self, config: KernelConfig, q: QProduct | None = None) -> list[str]:
        group = self._group(config)
        if not group:
            return super()._participants_from_spec(config, q)
        # the groups this agent may address are written into its own spec (``communication.groups``), by mas-ctl
        spec = getattr(config, "agent_spec", None) or {}
        communication = spec.get("communication") if isinstance(spec, dict) else None
        groups = communication.get("groups") if isinstance(communication, dict) else None
        return [group] if isinstance(groups, dict) and groups.get(group) else []

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        group = self._group(config)
        if st.next_idx == 0:
            st.next_idx = 1
            if group:
                send = ToolCallSpec(tool_name="send", tool_arguments={"target": group, "message": st.original_task})
                return schedule_parallel_tools_egress(q, run, config, [send])
            return dispatch_parallel(self, q, run, config, {p: st.original_task for p in st.participants})
        if group:
            sent = [
                r
                for r in run.events
                if r.seq > st.ledger_mark and r.tool_name == "send" and r.response_kind in ("TOOL_RESULT", "ERROR")
            ]
            merged = "\n".join(r.text.strip() for r in sent)
        else:
            replies = self._replies(run, st.ledger_mark)
            merged = self._labelled([replies[p] for p in st.participants if p in replies])
        return self._finish(q, merged or "Deterministic parallel run complete.")
