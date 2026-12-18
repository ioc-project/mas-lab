#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A communication pattern: which members of a group receive one send.

A group is a name for several agents. The pattern belongs to the sender, because one group can be broadcast to by
one agent and given to one member at a time by another.

A ``comm_pattern`` plugin is a pure function of its arguments: no I/O, no clock, no global state. What it needs to
remember (how many sends so far) is passed in as ``state`` by the caller, so the same arguments always give the same
answer. The contract: ``kind``, ``allowed`` (the parameters it reads) and ``choose``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

COMM_PATTERN_TYPE = "comm_pattern"


class CommPatternError(ValueError):
    """The policy or its parameters do not fit, or there is nobody to select."""


@dataclass(frozen=True)
class Selection:
    """The members a send goes to."""

    members: tuple[str, ...]


@dataclass
class CommPattern:
    """The contract a ``comm_pattern`` plugin implements. Subclass, set ``kind`` and override ``choose``.

    ``state`` is what the caller keeps for the group: ``sent``, the number of sends to it so far.
    """

    kind: ClassVar[str] = ""
    allowed: ClassVar[frozenset[str]] = frozenset()
    #: How the selection moves between sends, which a plugin must say: ``rotating`` (every member is reached over
    #: enough sends) or ``fixed`` (the same selection at every send).
    fairness: ClassVar[str] = ""
    params: Mapping[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.params = dict(self.params or {})
        unknown = sorted(set(self.params) - self.allowed)
        if unknown:
            raise CommPatternError(
                f"unknown parameter(s) {unknown} for communication pattern {self.kind!r} "
                f"(allowed: {sorted(self.allowed)})"
            )

    def choose(self, members: Sequence[str], key: str, state: Mapping[str, Any], seed: int) -> Selection:
        raise NotImplementedError

    def select(
        self,
        members: Sequence[str],
        *,
        key: str = "",
        state: Mapping[str, Any] | None = None,
        seed: int = 0,
    ) -> Selection:
        """The members the next send goes to: a subset of ``members``, in their order.

        Raises :class:`CommPatternError` for an empty member list.
        """
        if not members:
            raise CommPatternError(f"communication pattern {self.kind!r}: the group has no member to select")
        chosen = self.choose(list(members), str(key), state or {}, int(seed))
        order = {m: i for i, m in enumerate(members)}
        return Selection(tuple(sorted(chosen.members, key=order.__getitem__)))


def parse_policy(raw: Any) -> tuple[str, dict[str, Any], int]:
    """``(kind, params, seed)`` from an address policy: a pattern name or ``{kind, params, seed, deadline_s}``.

    Raises :class:`CommPatternError` for anything else, so a bad manifest fails the same way in mas-ctl and at
    send time.
    """
    if raw is None:
        return "all", {}, 0
    if isinstance(raw, str):
        if not raw.strip():
            raise CommPatternError(
                "an address policy is a communication pattern name or {kind, params, seed, deadline_s}"
            )
        return raw.strip(), {}, 0
    if not isinstance(raw, Mapping) or not isinstance(raw.get("kind"), str) or not raw["kind"].strip():
        raise CommPatternError("an address policy is a communication pattern name or {kind, params, seed, deadline_s}")
    params, seed = raw.get("params") or {}, raw.get("seed", 0)
    policy_deadline(raw)
    if not isinstance(params, Mapping):
        raise CommPatternError(f"address params must be a mapping, got {type(params).__name__}")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise CommPatternError(f"address seed must be an integer, got {seed!r}")
    return raw["kind"].strip(), dict(params), seed


def policy_deadline(raw: Any) -> float | None:
    """Seconds a group ``task`` waits for its members, from ``deadline_s`` of an address policy; None: no deadline."""
    value = raw.get("deadline_s") if isinstance(raw, Mapping) else None
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise CommPatternError(f"address deadline_s must be a positive number, got {value!r}")
    return float(value)


def build_pattern(raw: Any) -> tuple[CommPattern, int]:
    """The installed pattern an address policy names, and its seed. Raises :class:`CommPatternError`."""
    from mas.runtime.registry import PluginUnavailable, get_registry

    kind, params, seed = parse_policy(raw)
    info = get_registry().resolve_by_type(COMM_PATTERN_TYPE, kind)
    if info is None:
        raise CommPatternError(f"{kind!r} is not an installed comm_pattern plugin")
    try:
        return info.load_class()(params), seed
    except PluginUnavailable as exc:
        raise CommPatternError(f"communication pattern {kind!r} is not available: {exc}") from exc
