#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Memory as a context source: the assembler adds the best matches of a memory to the prompt, every turn.

This is the deterministic use of a memory. The model chooses nothing: the query is the text of the user's turn
(``ContextRequest.query``), the number of matches is the entry's ``context.top_k``, and the section goes where any
memory section goes. The same turn gives the same section in every arm of a lab, whatever the backend.
"""

from __future__ import annotations

from typing import Any, List, Optional

from mas.library.standard.lib.memory.host import MemoryHost
from mas.runtime.contracts.context_contract import ContextContract, ContextPart, ContextRequest


class MemoryContext(ContextContract):
    """One section per memory whose entry sets ``context``. A memory with no match, or a read that failed, adds none."""

    plugin_id = "memory_context@v1"

    def __init__(self, host: MemoryHost) -> None:
        super().__init__()
        self._host = host

    def collect_context(self, request: Optional[ContextRequest] = None) -> List[ContextPart]:
        query = (request.query if request is not None else "").strip()
        if not query:
            return []
        parts: List[ContextPart] = []
        for entry in self._host.entries.values():
            if entry.context is None:
                continue
            answer = self._host.read(entry.name, {"search": query, "limit": entry.top_k})
            items = answer.get("items") if answer.get("status", "ok") != "error" else None
            if not items:
                continue
            lines = [f"- {_text(item)}" for item in items if _text(item)]
            if not lines:
                continue
            body = f"{entry.section}\n" + "\n".join(lines)
            parts.append(
                ContextPart.memory(
                    content=body,
                    source=f"memory:{entry.name}",
                    section_id=f"memory/{entry.name}",
                    token_estimate=max(1, len(body) // 4),
                    metadata={"memory": entry.name, "items_count": len(lines)},
                    provenance={
                        "mechanism": "memory_read",
                        "trigger": "context_request",
                        "actor": f"memory:{entry.name}",
                        "source_type": "memory",
                    },
                )
            )
        return parts


def _text(item: Any) -> str:
    content = item.get("content") if isinstance(item, dict) else item
    return str(content).strip() if content is not None else ""
