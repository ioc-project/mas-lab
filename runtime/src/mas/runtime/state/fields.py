#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Declared state fields: a dataclass field plus the load and backtrack rules."""

from __future__ import annotations

from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from typing import Any, Literal

MergeRule = Literal["replace", "union", "max"]

_METADATA = "mas_state"
_MERGE = frozenset({"replace", "union", "max"})


def state_field(
    default: Any = MISSING,
    *,
    default_factory: Any = MISSING,
    cumulative: bool = False,
    merge: MergeRule = "replace",
) -> Any:
    """A dataclass field the kernel serializes. A plain ``field()`` is not state.

    A point in time is stored as an absolute wall-clock float (``time.time()``): it means
    the same after a load and after a rewind, so an expiry survives both. There is no
    monotonic-clock field: a monotonic reading means nothing in another process.
    ``merge`` is checked against the annotation when the map is declared.
    """
    if merge not in _MERGE:
        raise ValueError(f"merge must be one of {sorted(_MERGE)}, got {merge!r}")
    if default is not MISSING and default_factory is not MISSING:
        raise ValueError("state_field() cannot take both default and default_factory")
    meta = {
        _METADATA: True,
        "cumulative": bool(cumulative),
        "merge": merge,
    }
    if default is not MISSING:
        return field(default=default, metadata=meta)
    if default_factory is not MISSING:
        return field(default_factory=default_factory, metadata=meta)
    return field(metadata=meta)


def is_state_field(fld: Any) -> bool:
    return bool(fld.metadata.get(_METADATA))


def state_fields_of(obj_or_cls: Any) -> tuple[Any, ...]:
    cls = obj_or_cls if isinstance(obj_or_cls, type) else type(obj_or_cls)
    if not is_dataclass(cls):
        return ()
    return tuple(fld for fld in fields(cls) if is_state_field(fld))


@dataclass
class PluginState:
    """A named map. Only fields made with ``state_field`` are serialized."""

    def refresh(self) -> None:
        """Called before a read through a view. A map derived from another map rebuilds its fields here."""

    def before_snapshot(self) -> None:
        """Called before this map is encoded. Copy live, non-state structures into the state fields here.

        A map whose owner keeps its data in its own structures fills the fields here instead of
        on every write, so the hot path costs nothing until a checkpoint is taken.
        """

    def after_restore(self) -> None:
        """Called once after a restore applied this map. Rebuild derived, non-state fields here."""

    def __post_init__(self) -> None:
        from mas.runtime.state.codec import check_state_class

        check_state_class(type(self))


class Stateful:
    """A plugin that owns a map. ``state`` is the live object the owner writes."""

    plugin_id: str = ""
    state: PluginState

    def declare_into(
        self,
        registry: Any,
        *,
        name: str = "",
        owner: str = "",
        kind: str,
        agent_id: str = "",
        instance: str = "",
    ) -> None:
        from mas.runtime.contracts.apis import declared_uses
        from mas.runtime.state.registry import GATED_KINDS, plugin_map_name

        map_name = name or plugin_map_name(self.plugin_id, agent_id=agent_id, instance=instance)
        if not map_name:
            raise ValueError("Stateful plugin_id is required to declare a map")
        uses = None
        if kind in GATED_KINDS:  # the APIs this class declared decide how its map is saved and restored
            uses = declared_uses(type(self), kind)
        registry.declare(
            map_name, self.state, owner=owner or f"{type(self).__name__}({self.plugin_id})", kind=kind, uses=uses
        )
