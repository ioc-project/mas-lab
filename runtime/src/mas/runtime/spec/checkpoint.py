#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Checkpoint cadence and retention policy from ``spec.checkpoint`` (the agent schema checks its shape)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class CheckpointSpecError(ValueError):
    """The checkpoint policy asks for something its storage cannot do."""


@dataclass(frozen=True)
class CheckpointPolicy:
    """Checkpointing behavior selected by one agent manifest.

    ``mode`` is cadence (when to capture). ``storage_kind`` is location
    (memory, disk, or both). When storage is omitted, ``in_memory`` mode
    means memory-only; ``on_event`` / ``every_turn`` mean disk.
    """

    mode: str = "none"
    triggers: tuple[str, ...] = ()
    every_n_turns: int | None = None
    retention_mode: str = "all"
    retention_n: int = 5
    portability: str = "self_contained"
    auto_resume_latest: bool = False
    storage_kind: str = ""
    storage_path: str = ""

    def resolved_storage(self) -> str:
        """``memory``, ``disk``, ``hybrid``, or ``none`` after applying aliases."""
        if self.storage_kind:
            return self.storage_kind
        if self.mode == "in_memory":
            return "memory"
        if self.mode in {"every_turn", "on_event"}:
            return "disk"
        return "none"

    def uses_disk(self) -> bool:
        return self.resolved_storage() in {"disk", "hybrid"}

    def uses_memory(self) -> bool:
        return self.resolved_storage() in {"memory", "hybrid"}

    def is_shallow(self) -> bool:
        """True when the checkpoint stores pointers into a persisted archive."""
        return self.portability == "reference"

    def is_deep(self) -> bool:
        """True when the checkpoint hydrates every archive payload."""
        return self.portability == "self_contained"


_PORTABILITY_ALIASES = {
    "self_contained": "self_contained",
    "deep": "self_contained",
    "reference": "reference",
    "shallow": "reference",
}


def canonicalize_portability(raw: Any) -> str:
    """Map ``deep``/``shallow`` onto ``self_contained``/``reference``."""
    return _PORTABILITY_ALIASES[str(raw or "self_contained").strip()]


def _storage(raw: Any) -> tuple[str, str]:
    """``(kind, path)`` from a string or a ``{kind, path}`` object."""
    if isinstance(raw, dict):
        return str(raw.get("kind") or "").strip(), str(raw.get("path") or "").strip()
    return str(raw or "").strip(), ""


def parse_checkpoint_policy(raw: Any) -> CheckpointPolicy:
    """The policy of ``spec.checkpoint``, with the defaults and aliases applied.

    The agent schema checks the shape (keys, enums, ranges); the one rule it cannot say is checked here."""
    if raw is None:
        return CheckpointPolicy()
    retention = raw.get("retention") or {}
    storage_kind, storage_path = _storage(raw.get("storage"))
    policy = CheckpointPolicy(
        mode=raw.get("mode", "none"),
        triggers=tuple(dict.fromkeys(raw.get("triggers", []))),
        every_n_turns=raw.get("every_n_turns"),
        retention_mode=retention.get("mode", "all"),
        retention_n=retention.get("n", 5),
        portability=canonicalize_portability(raw.get("portability")),
        auto_resume_latest=raw.get("auto_resume_latest", False),
        storage_kind=storage_kind,
        storage_path=storage_path,
    )
    if policy.auto_resume_latest and not policy.uses_disk():
        raise CheckpointSpecError("spec.checkpoint.auto_resume_latest requires disk or hybrid storage")
    return policy
