#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An in-memory capture of the kernel: the state is values, so a capture shares them.

Every field of the product state and the ledger is a value that an operation replaces and never changes, so a capture
holds a reference to each: nothing is copied, and what the kernel does next cannot reach the capture. The one field that
can be changed in place is the data of a pattern of the first plugin API, copied deep for it.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.machines.design_pattern.protocol import uses_first_api


@dataclass(frozen=True)
class CowKernel:
    """In-memory kernel capture. Not a serialization format."""

    q: QProduct
    run: RunLedger
    pattern_plugin_id: str | None = None
    machines: Any = field(default_factory=dict)  # the state of each policy table (``PolicySet.encode``)

    def materialize(self) -> dict[str, Any]:
        from mas.runtime.kernel.state_serialize import q_product_to_dict, run_to_dict

        return {
            "q": q_product_to_dict(self.q),
            "run": run_to_dict(self.run),
            "pattern_plugin_id": self.pattern_plugin_id,
            "machines": dict(self.machines),
        }


def capture_kernel(kernel: Any) -> CowKernel:
    """The kernel as it is now, as values: later steps of the kernel leave the capture as it is."""
    policies = getattr(kernel, "policies", None)
    config = getattr(kernel, "config", None)
    return CowKernel(
        q=kernel.q.mark(deep=uses_first_api(type(getattr(kernel, "plugin", None)))),
        run=copy.copy(kernel.run),
        pattern_plugin_id=getattr(config, "pattern_plugin_id", None),
        machines=policies.encode() if policies is not None else {},
    )


def restore_kernel(kernel: Any, captured: CowKernel | dict[str, Any]) -> None:
    """Put the kernel back to a capture (the capture stays as it was)."""
    if isinstance(captured, CowKernel):
        kernel.q.rewind(captured.q.mark(deep=True))
        kernel.run.rewind(captured.run.mark())
        if getattr(kernel, "policies", None) is not None:
            kernel.policies.decode(captured.machines)
        return
    kernel.restore(captured)
