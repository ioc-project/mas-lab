#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One registry of named maps per session. The kernel owns them; owners write."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, fields, is_dataclass
from typing import Any, Protocol, runtime_checkable

from mas.runtime.boundary.apis import build_api
from mas.runtime.state.codec import (
    StateCodecError,
    apply_state,
    check_state_class,
    decode_state,
    encode_state,
    is_default_state,
)
from mas.runtime.state.fields import PluginState, state_fields_of

logger = logging.getLogger("mas.runtime.state")

# Plugin kinds that may own a map. Adding a kind is one line.
STATEFUL_KINDS: frozenset[str] = frozenset(
    {
        "governance",
        "system_plugin",
        "hitl_responder",
        "tool_provider",
        "memory",
        "agent_comm",
        "layer",
        "skill_catalog",
        "skill_impl",
        "identity_scheme",
        "engine_tool_provider",
        "tool",
        "receive_api",
    }
)
KERNEL_KIND = "kernel"
#: Plugin kinds whose map is saved and restored through the APIs they declared (``state.save``, ``state.restore``).
GATED_KINDS: frozenset[str] = frozenset({"memory"})


def _save_state(state: PluginState) -> dict[str, Any]:
    """The door ``state.save``: the map as a checkpoint holds it."""
    state.before_snapshot()
    return encode_state(state)


def _restore_state(state: PluginState, blob: dict[str, Any], in_process: bool) -> tuple[dict[str, Any], list[str]]:
    """The door ``state.restore``: the blob decoded against the map (nothing is applied until the host applies it)."""
    return decode_state(state, blob, in_process=in_process)


def state_doors() -> dict[str, Callable[..., Any]]:
    """The host's own function behind each state API (what the kit checks the gate against)."""
    return {"state.save": _save_state, "state.restore": _restore_state}


class _ReadOnlyMap(Mapping):
    """Lazy read-only view of a dict: values come back frozen too."""

    __slots__ = ("_d",)

    def __init__(self, data: dict[Any, Any]) -> None:
        self._d = data

    def __getitem__(self, key: Any) -> Any:
        return _freeze(self._d[key])

    def __iter__(self) -> Iterator[Any]:
        return iter(list(self._d))

    def __len__(self) -> int:
        return len(self._d)


class _ReadOnlySeq(Sequence):
    __slots__ = ("_s",)

    def __init__(self, data: list[Any]) -> None:
        self._s = data

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return tuple(_freeze(item) for item in self._s[index])
        return _freeze(self._s[index])

    def __len__(self) -> int:
        return len(self._s)


class _ReadOnlySet(Set):
    __slots__ = ("_s",)

    def __init__(self, data: set[Any]) -> None:
        self._s = data

    def __contains__(self, item: object) -> bool:
        return item in self._s

    def __iter__(self) -> Iterator[Any]:
        return iter(list(self._s))

    def __len__(self) -> int:
        return len(self._s)


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return _ReadOnlyMap(value)
    if isinstance(value, list):
        return _ReadOnlySeq(value)
    if isinstance(value, set):
        return _ReadOnlySet(value)
    if is_dataclass(value) and not isinstance(value, type):
        return StateView(value)
    return value


class StateView:
    """Read-only proxy of a live map, frozen all the way down.

    Only state fields are visible. dicts, lists, sets and nested dataclasses come back as
    read-only wrappers over the owner's objects (no copy, so reading is cheap and always
    current); scalars, tuples and frozensets are immutable already. A reader cannot
    mutate anything it reaches through a view.
    """

    __slots__ = ("_state",)

    def __init__(self, state: Any) -> None:
        object.__setattr__(self, "_state", state)

    def __getattr__(self, name: str) -> Any:
        state = object.__getattribute__(self, "_state")
        if isinstance(state, PluginState):
            state.refresh()
        names = {fld.name for fld in (state_fields_of(state) or fields(state))}
        if name not in names:
            raise AttributeError(f"state view has no field {name!r}")
        return _freeze(getattr(state, name))

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("state view is read-only")


@dataclass
class _Entry:
    name: str
    state: PluginState
    owner: str
    kind: str
    save: Callable[[PluginState], dict[str, Any]] = _save_state
    restore: Callable[..., tuple[dict[str, Any], list[str]]] = _restore_state


class StateRegistry:
    """Named maps for one session. ``declare`` is the only way to add one.

    Threading: no lock. An owner writes from the kernel loop or a tool thread; encoding
    reads each collection through one builtin copy, so a concurrent write cannot break the
    iteration, but a checkpoint taken while a turn is running may see one collection newer
    than another. Checkpoints are taken between turns.
    """

    def __init__(self) -> None:
        self._maps: dict[str, _Entry] = {}
        # name -> (blob, loaded in-process): blobs whose owner has not declared yet
        self._pending: dict[str, tuple[dict[str, Any], bool]] = {}
        self._warned: set[str] = set()

    def declare(
        self,
        name: str,
        state: PluginState,
        *,
        owner: str,
        kind: str = KERNEL_KIND,
        uses: Collection[str] | None = None,
    ) -> None:
        """Add a map. ``uses`` is what the owner's class declared: for a kind in :data:`GATED_KINDS` the map is saved
        and restored only through the ``state.save`` and ``state.restore`` it declared (a call to the other is refused).
        A kind that is gated and gives no ``uses`` declares nothing."""
        if not name:
            raise ValueError("map name must be non-empty")
        if kind != KERNEL_KIND and kind not in STATEFUL_KINDS:
            raise ValueError(f"plugin kind {kind!r} cannot own state; add it to STATEFUL_KINDS")
        if not isinstance(state, PluginState):
            raise TypeError(f"map {name!r} must be a PluginState, got {type(state).__name__}")
        try:
            check_state_class(type(state))
        except TypeError as exc:
            raise type(exc)(f"map {name!r}: {exc}") from None
        existing = self._maps.get(name)
        if existing is not None:
            if existing.state is state:
                return
            raise ValueError(
                f"map {name!r} is already declared by {existing.owner!r}; {owner!r} cannot declare it. "
                "Give the second instance its own name (instance=...)."
            )
        pending = self._pending.get(name)
        if pending is not None:
            # All or nothing: a blob that does not decode, or an after_restore that raises, leaves
            # the state as it was, the blob waiting and the map undeclared.
            blob, in_process = pending
            try:
                values, unknown = decode_state(state, blob, in_process=in_process)
            except StateCodecError as exc:
                raise StateCodecError(f"map {name!r}: {exc}") from None
            self._apply_all([(name, state, values)])
            del self._pending[name]
            self._warn_unknown(name, unknown)
        entry = _Entry(name=name, state=state, owner=owner, kind=kind)
        if kind in GATED_KINDS:
            api = build_api(kind, owner, uses or (), state_doors(), probe=lambda: encode_state(state))
            entry.save, entry.restore = api.state.save, api.state.restore
        self._maps[name] = entry

    def has(self, name: str) -> bool:
        return name in self._maps

    def owned(self, name: str) -> PluginState:
        return self._maps[name].state

    def owner_of(self, name: str) -> str:
        return self._maps[name].owner

    def view(self, name: str) -> StateView:
        return StateView(self._maps[name].state)

    def snapshot(self) -> dict[str, Any]:
        """Every declared map (and every blob still waiting for an owner), as fresh objects."""
        return self._encode_all(digest=None)

    def snapshot_and_digest(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """``snapshot()`` plus the digest input from the same encoding: plugin maps that differ
        from a fresh instance, and the waiting blobs. A run that never filled a map keeps its
        snapshot id. A checkpoint does not skip defaults: a map absent from a payload is left as
        the owner has it on load, so a map at its defaults must be written to be restored to them.
        """
        digest: dict[str, Any] = {}
        return self._encode_all(digest=digest), digest

    def _encode_all(self, *, digest: dict[str, Any] | None) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        for name, entry in list(self._maps.items()):
            try:
                payload[name] = entry.save(entry.state)
            except StateCodecError as exc:
                raise StateCodecError(f"map {name!r}: {exc}") from None
            if digest is not None and entry.kind != KERNEL_KIND and not is_default_state(entry.state):
                digest[name] = payload[name]
        for name, (blob, _) in list(self._pending.items()):
            payload[name] = copy.deepcopy(blob)
            if digest is not None:
                digest[name] = payload[name]
        return payload

    def restore(self, payload: dict[str, Any] | None, *, in_process: bool) -> None:
        """Apply the maps present in *payload*; a map absent from it is left as it is."""
        self.prepare_restore(payload, in_process=in_process)()

    def prepare_restore(self, payload: dict[str, Any] | None, *, in_process: bool) -> Callable[[], None]:
        """Decode and validate every map into temporaries; return the function that applies them.

        Nothing changes until the returned function runs. It applies every map, then runs every
        ``after_restore``; if anything raises, every map goes back to what it was and the error
        is raised (``StateCodecError`` naming map and field when the payload did not decode).
        """
        if payload is None:
            return lambda: None
        if not isinstance(payload, dict):
            raise StateCodecError(f"maps: expected an object, got {type(payload).__name__}")
        decoded: list[tuple[str, PluginState, dict[str, Any]]] = []
        waiting: dict[str, tuple[dict[str, Any], bool]] = {}
        for name, blob in payload.items():
            entry = self._maps.get(name)
            if entry is None:
                if not isinstance(blob, dict) or not all(isinstance(key, str) for key in blob):
                    raise StateCodecError(f"map {name!r}: expected an object with string keys")
                waiting[name] = (copy.deepcopy(blob), in_process)
                continue
            try:
                values, unknown = entry.restore(entry.state, blob, in_process)
            except StateCodecError as exc:
                raise StateCodecError(f"map {name!r}: {exc}") from None
            self._warn_unknown(name, unknown)
            decoded.append((name, entry.state, values))

        def apply() -> None:
            self._apply_all(decoded)
            for name in waiting:
                if name not in self._warned:
                    self._warned.add(name)
                    logger.warning("checkpoint map %s has no owner in this runtime; ignored", name)
            self._pending.update(waiting)

        return apply

    @staticmethod
    def _apply_all(decoded: list[tuple[str, PluginState, dict[str, Any]]]) -> None:
        """Apply every map, then every ``after_restore`` (so a hook sees all maps new); undo all on failure."""
        saved = [
            (state, {fld.name: copy.deepcopy(getattr(state, fld.name)) for fld in state_fields_of(state)})
            for _, state, _ in decoded
        ]
        try:
            for _, state, values in decoded:
                apply_state(state, values)
            for name, state, _ in decoded:
                try:
                    state.after_restore()
                except BaseException as exc:
                    exc.add_note(f"while restoring map {name!r}")
                    raise
        except BaseException:
            for state, before in saved:
                apply_state(state, before)
            for state, _ in saved:
                try:
                    state.after_restore()  # rebuild what derives from the state that is back
                except Exception:
                    logger.exception("after_restore failed while undoing a restore")
            raise

    def _warn_unknown(self, name: str, unknown: list[str]) -> None:
        for field_name in unknown:
            key = f"{name}.{field_name}"
            if key not in self._warned:
                self._warned.add(key)
                logger.warning("checkpoint map %s has no field %s; not applied", name, field_name)


def plugin_map_name(plugin_id: str, *, agent_id: str = "", instance: str = "") -> str:
    """``<agent id>/<plugin id>[/<instance>]``. Kernel maps use a plain name instead."""
    parts = [part for part in (agent_id, plugin_id, instance) if part]
    return "/".join(parts) if parts else plugin_id


@runtime_checkable
class DeclaresTools(Protocol):
    """A tool provider that walks its instances and declares those that opted into Stateful."""

    def declare_tools(self, registry: StateRegistry, *, agent_id: str = "") -> None: ...


@runtime_checkable
class DeclaresState(Protocol):
    """A link or layer that owns state and declares it when the session hands it its registry."""

    def declare_state(self, registry: StateRegistry, *, agent_id: str = "") -> None: ...


def bind_stateful(
    plugin: object, registry: StateRegistry, *, agent_id: str = "", kind: str = "governance", instance: str = ""
) -> None:
    """Declare a Stateful plugin's map, walking a governance chain when that is what was attached.

    ``instance`` names the map when the same plugin class is attached more than once in an agent.
    """
    from mas.runtime.boundary.gov.plugin import GovernancePluginChain
    from mas.runtime.state.fields import Stateful

    if isinstance(plugin, GovernancePluginChain):
        for child in plugin.plugins:
            bind_stateful(child, registry, agent_id=agent_id, kind=kind)
        return
    if not isinstance(plugin, Stateful):
        return
    plugin.declare_into(registry, agent_id=agent_id, kind=kind, instance=instance)
