#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The effect behind the journal table (``journal.machine.yaml``): append one line to the store the agent was given.

A line is a JSON object: ``seq`` (its place in the journal), ``kind`` (``intent`` for a call about to leave, ``result``
for what came back), the tool, its arguments and, for a result, whether it succeeded and, when the call went through
a route table, the route that ran it (``route``) and the table's ``version`` (``route_table``). The arguments are what a
replay needs, so they are written as they are: a journal of an agent that handles secrets is as private as the secrets.

The store is a service of the policy set (``PolicySet(..., services={"journal": FileJournal(path)})``), so two agents
never share a journal by accident and a test gives its own. A store is anything with ``append(line) -> bool``; a
failure (an exception or ``False``) is an ``failed`` answer, never an exception in the middle of a turn.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Protocol

from mas.runtime.machines.effects import effect


class JournalStore(Protocol):
    def append(self, line: dict[str, Any]) -> bool: ...


class FileJournal:
    """A journal in a JSON-lines file; each line is flushed and synced before ``append`` returns ``True``."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._seq = sum(1 for _ in self.path.open("rb")) if self.path.exists() else 0

    def append(self, line: dict[str, Any]) -> bool:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"seq": self._seq, **line}, default=str, sort_keys=True) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError:
                return False
            self._seq += 1
            return True

    def lines(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(raw) for raw in self.path.read_text(encoding="utf-8").splitlines() if raw.strip()]


@effect("journal.append", contract="journal.append/v1", answers=("acked", "failed"), writes=("journal",))
def append(ctx: Any) -> str:
    """Write the line of the event in ``ctx.facts`` to ``ctx.services['journal']``."""
    store = ctx.services.get("journal")
    facts = ctx.facts
    line: dict[str, Any] = {
        "kind": "intent" if facts.get("op") == "TOOL_CALL" else "result",
        "tool": facts.get("tool", ""),
        "args": facts.get("args") or {},
    }
    if "ok" in facts:
        line["ok"] = bool(facts["ok"])
    if facts.get("route"):  # which route ran the call, and the version of the route table, so a replay can check it
        line["route"], line["route_table"] = facts["route"], facts.get("route_table", "")
    try:
        return "acked" if store is not None and store.append(line) else "failed"
    except Exception:  # a store that raises is a store that failed
        return "failed"
