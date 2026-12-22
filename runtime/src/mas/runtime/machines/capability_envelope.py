#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""M_tool / M_model envelope δ — capability posture on contract start and end (rows of ``kernel/peers.yaml``)."""

from __future__ import annotations

from dataclasses import dataclass

from mas.runtime.kernel.envelope import EnvelopeContext
from mas.runtime.schema.envelope import ContractKind, EnvelopeSymbol

# The kind a contract's end is read as when the call left no return.
_DEFAULT_KIND = {
    ContractKind.TOOL: "TOOL_RESULT",
    ContractKind.MODEL: "MODEL_TEXT",
    ContractKind.TRANSPORT: "TRANSPORT_ACK",
}


@dataclass
class CapabilityEnvelopeMachine:
    """Steps on CONTRACT_START / CONTRACT_END."""

    machine_id: str = "M_capability"
    reacts = frozenset({EnvelopeSymbol.CONTRACT_START, EnvelopeSymbol.CONTRACT_END})

    def step(self, symbol: EnvelopeSymbol, ctx: EnvelopeContext) -> None:
        if symbol == EnvelopeSymbol.CONTRACT_START:
            ctx.q.peer("start", contract=ctx.contract.value)
        elif symbol == EnvelopeSymbol.CONTRACT_END:
            event = ctx.ingress_event
            kind = event.response_kind if event else _DEFAULT_KIND.get(ctx.contract, "")
            ctx.q.peer("end", contract=ctx.contract.value, op=ctx.scheduled_op, kind=kind)
