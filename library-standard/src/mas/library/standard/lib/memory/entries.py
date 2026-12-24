#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.memory``: the memories an agent has, and how each is used.

Each key is a name the agent chooses for one memory. What the entry says is *how it is used*, never where it lives:

.. code-block:: yaml

    memory:
      facts:
        context: {top_k: 3}                              # the assembler adds the best matches to the prompt
        tools: {search: memory-search, store: remember}  # the model may call these, under these names
        lifetime: session                                # or call: open the store for each operation

Where it lives is ``bind.memory`` of a Flavour; ``fill_agent_defaults`` writes the bound address into the entry as
``binding`` (``url``, ``secret``, ``params``), so a compiled spec shows it. An entry with neither ``context`` nor
``tools`` is declared and unseen: seeds can still be written into it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.contracts.memory_contract import MemoryBinding

NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
TOOL_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
#: The operations a memory can offer the model, and how traces read each.
OPS = ("search", "store", "forget")
LIFETIMES = ("session", "call")
DEFAULT_TOP_K = 3
MAX_TOP_K = 50
_KEYS = {"context", "tools", "lifetime", "binding"}


@dataclass(frozen=True)
class MemoryEntry:
    name: str
    binding: MemoryBinding
    context: Mapping[str, Any] | None = None
    tools: Mapping[str, str] = field(default_factory=dict)
    lifetime: str = "session"

    @property
    def top_k(self) -> int:
        return int((self.context or {}).get("top_k", DEFAULT_TOP_K))

    @property
    def section(self) -> str:
        return str((self.context or {}).get("section") or f"Relevant memories ({self.name})")


def _fail(where: str, message: str) -> ValueError:
    return ValueError(f"{where} {message}")


def _context(raw: Any, where: str) -> dict[str, Any] | None:
    if raw is None or raw is False:
        return None
    if raw is True:
        raw = {}
    if not isinstance(raw, Mapping):
        raise _fail(where, "must be true or an object (top_k, section)")
    unknown = sorted(set(raw) - {"top_k", "section"})
    if unknown:
        raise _fail(where, f"has no setting {unknown[0]!r}; the settings are top_k and section")
    top_k = raw.get("top_k", DEFAULT_TOP_K)
    if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= MAX_TOP_K:
        raise _fail(f"{where}.top_k", f"must be an integer from 1 to {MAX_TOP_K}")
    section = raw.get("section")
    if section is not None and (not isinstance(section, str) or not section.strip()):
        raise _fail(f"{where}.section", "must be a non-empty string")
    return {"top_k": top_k, **({"section": section} if section else {})}


def _tools(raw: Any, where: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise _fail(where, f"must map an operation ({', '.join(OPS)}) to a tool name")
    out: dict[str, str] = {}
    for op, name in raw.items():
        if op not in OPS:
            raise _fail(where, f"has no operation {op!r}; the operations are {', '.join(OPS)}")
        if not isinstance(name, str) or not TOOL_NAME.fullmatch(name):
            raise _fail(f"{where}.{op}", "must be a tool name: letters, digits, _ and -, at most 64")
        out[op] = name
    return out


def _binding(raw: Any, name: str, agent_id: str, where: str) -> MemoryBinding:
    from mas.runtime.registry.memory_stores import DEFAULT_URL

    if raw is None:
        return MemoryBinding(name=name, agent_id=agent_id, url=DEFAULT_URL)
    if not isinstance(raw, Mapping):
        raise _fail(where, "is written by the compile step from bind.memory; do not set it by hand")
    params = raw.get("params") or {}
    if not isinstance(params, Mapping):
        raise _fail(f"{where}.params", "must be an object")
    plugin = str(raw.get("plugin") or "")
    return MemoryBinding(
        name=name,
        agent_id=agent_id,
        url=str(raw.get("url") or ("" if plugin else DEFAULT_URL)),
        plugin=plugin,
        secret=raw.get("secret"),
        params=dict(params),
    )


def parse_memory(spec: Mapping[str, Any] | None, agent_id: str) -> dict[str, MemoryEntry]:
    """The memories of ``spec.memory``, checked. Any mistake names the field."""
    raw = (spec or {}).get("memory")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(
            "spec.memory must map a name to the entry for that memory (context, tools, lifetime); "
            "a list or a backend name is not accepted"
        )
    out: dict[str, MemoryEntry] = {}
    taken: dict[str, str] = {}
    for name, entry in raw.items():
        where = f"spec.memory.{name}"
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError(f"spec.memory key {name!r} must be a name: lower case letters, digits, _ and -")
        entry = {} if entry is None else entry
        if not isinstance(entry, Mapping):
            raise _fail(where, "must be an object")
        unknown = sorted(set(entry) - _KEYS)
        if unknown:
            raise _fail(where, f"has no setting {unknown[0]!r}; the settings are context, tools and lifetime")
        lifetime = entry.get("lifetime", "session")
        if lifetime not in LIFETIMES:
            raise _fail(f"{where}.lifetime", f"must be one of {', '.join(LIFETIMES)}")
        tools = _tools(entry.get("tools"), f"{where}.tools")
        for op, tool in tools.items():
            if tool in taken:
                raise _fail(f"{where}.tools.{op}", f"names {tool!r}, which {taken[tool]} already uses")
            taken[tool] = f"{where}.tools"
        out[name] = MemoryEntry(
            name=name,
            binding=_binding(entry.get("binding"), name, agent_id, f"{where}.binding"),
            context=_context(entry.get("context"), f"{where}.context"),
            tools=tools,
            lifetime=lifetime,
        )
    return out
