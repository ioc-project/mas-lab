#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a caller may do to a live session, in one vocabulary: the session-tree path of the CLI overrides.

``.agent.spec.models[main].temperature``, ``.session.queue``, ``.state.usage``. A plugin's library row declares the
paths it reads and writes under ``attributes.effects``; a control call has the effects listed in :data:`EFFECTS`; a
caller's :class:`~mas.runtime.boundary.control.contract.ControlCapability` is a set of read patterns and a set of write
patterns. The three are compared with :func:`covers`: a pattern covers the paths below it, and ``[*]`` stands for any
row. There is no other way to scope a handle.
"""

from __future__ import annotations

from collections.abc import Iterable

from mas.runtime.spec.path_model import OverridePath, PathSegment
from mas.runtime.spec.path_parser import parse_override


def parse_path(text: str) -> OverridePath:
    """The session-tree path in *text*, a concrete path or a pattern; ``ValueError`` when it is not one."""
    return parse_override(f"{text}=null").path


def _segment_covers(pattern: PathSegment, segment: PathSegment) -> bool:
    if pattern.name != segment.name:
        return False
    if pattern.wildcard or (pattern.selector is None and pattern.map_key is None):
        return True  # ``[*]``, or a name alone: any row below it
    return (pattern.selector, pattern.map_key) == (segment.selector, segment.map_key) and not segment.wildcard


def covers(patterns: Iterable[str], path: str) -> bool:
    """True when one of *patterns* is *path* or a parent of it."""
    target = parse_path(path)
    for text in patterns:
        pattern = parse_path(text)
        if (pattern.root, pattern.parent) != (target.root, target.parent):
            continue
        if pattern.target_name not in (None, target.target_name) and not pattern.wildcard_target:
            continue
        if len(pattern.segments) <= len(target.segments) and all(
            _segment_covers(a, b) for a, b in zip(pattern.segments, target.segments, strict=False)
        ):
            return True
    return False


def allowed(reads: frozenset[str] | None, writes: frozenset[str] | None, op: str, path: str) -> bool:
    """Whether a caller with these patterns may ``op`` (``read`` or ``write``) *path*.

    ``None`` leaves that side unrestricted. A caller may read what it may write.
    """
    if op == "write":
        return writes is None or covers(writes, path)
    return reads is None or covers([*reads, *(writes or ())], path)


def narrow(mine: frozenset[str] | None, theirs: frozenset[str] | None) -> frozenset[str] | None:
    """The patterns both sides allow: each pattern of one side that the other side covers."""
    if mine is None:
        return theirs
    if theirs is None:
        return mine
    return frozenset(p for p in mine if covers(theirs, p)) | frozenset(p for p in theirs if covers(mine, p))


_LIFECYCLE = ".session.lifecycle"
_QUEUE = ".session.queue"
_INPUT = ".session.queue.input"  # a turn appended at the tail
_STEER = ".session.queue.steer"  # input that steers the turn in progress
_ORDER = ".session.queue.order"  # reordering, cancelling and re-actioning what is queued
_HISTORY = ".session.history"
_INFLIGHT = ".session.inflight"
_CHECKPOINTS = ".session.checkpoints"
_FORK = ".session.fork"
_MEMORY = ".session.working_memory"
_CONTEXT = ".session.context"
# what a snapshot holds and a navigation restores
_STATE = (_LIFECYCLE, _QUEUE, _HISTORY, _INFLIGHT, _CHECKPOINTS, _MEMORY)
# restoring a checkpoint rewrites each of them; that is a different act from appending to or reordering them
_RESTORE = tuple(f"{path}.restore" for path in _STATE)
_TOOLS = ".agent.spec.tools[*].enabled"
_PEERS = ".agent.spec.communication.peers[*].enabled"
_LAYERS = ".agent.spec.layer_state"

# method -> (op, path) effects. ``set_spec_values`` has none here: its paths are the ones the call names, and the
# ones it measures. ``run_script`` has none: each step it runs is a control call of its own.
EFFECTS: dict[str, tuple[tuple[str, str], ...]] = {
    "pause": (("write", _LIFECYCLE),),
    "resume": (("write", _LIFECYCLE),),
    "send_message": (("write", _INPUT),),
    "steer": (("write", _STEER), ("write", _INFLIGHT)),
    "steer_modes": (("read", _QUEUE),),
    "discard_last": (("write", f"{_HISTORY}.restore"), ("write", f"{_MEMORY}.restore")),
    "inspect": tuple(("read", path) for path in _STATE),
    "inspect_context": (("read", _HISTORY), ("read", _MEMORY), ("read", _CONTEXT)),
    "inspect_archive": (("read", _HISTORY),),
    "snapshot": (*(("read", path) for path in _STATE), ("write", _CHECKPOINTS)),
    "persist": (("write", _CHECKPOINTS),),
    "list_checkpoints": (("read", _CHECKPOINTS),),
    "navigate": tuple(("write", path) for path in _RESTORE),
    "run_script": (),
    "enqueue_input": (("write", _INPUT),),
    "peek_queue": (("read", _QUEUE),),
    "inspect_queue": (("read", _QUEUE),),
    "reorder_queue": (("write", _ORDER),),
    "cancel_queued": (("write", _ORDER),),
    "set_queued_action": (("write", _ORDER),),
    "cancel_inflight": (("write", _INFLIGHT),),
    "fork_investigation": (*(("read", path) for path in _STATE), ("write", _FORK)),
    "disable_tool": (("write", _TOOLS),),
    "enable_tool": (("write", _TOOLS),),
    "disable_peer": (("write", _PEERS),),
    "enable_peer": (("write", _PEERS),),
    "set_spec_values": (),
    "layer_state": (("read", _LAYERS),),
    "swap_layer_state": (("write", _LAYERS),),
}


def effects_of(*methods: str) -> tuple[frozenset[str], frozenset[str]]:
    """The ``(reads, writes)`` patterns that exactly allow *methods*: how a surface is built from its calls."""
    reads: set[str] = set()
    writes: set[str] = set()
    for method in methods:
        for op, path in EFFECTS[method]:
            (writes if op == "write" else reads).add(path)
    return frozenset(reads), frozenset(writes)


def method_allowed(reads: frozenset[str] | None, writes: frozenset[str] | None, method: str) -> bool:
    """Whether a caller with these patterns may make the control call *method*: each of its effects is inside them."""
    return all(allowed(reads, writes, op, path) for op, path in EFFECTS[method])


def row_for(plugin_class: type) -> dict[str, list[str]] | None:
    """The ``effects`` (``reads``, ``writes``) the library row of *plugin_class* declares, or ``None`` if none.

    The row is found by the module and class name of the class, so nothing is imported and no file is read beyond the
    registry. A verifier (a conformance kit, ``mas-ctl validate``) reads what a plugin declares here.
    """
    from mas.runtime.registry import get_registry

    module, name = plugin_class.__module__, plugin_class.__qualname__
    for entry in get_registry().all_entries():
        if any(v.module == module and v.class_name == name for v in entry.variants.values()):
            declared = entry.attributes.get("effects")
            if declared is None:
                return None
            return {"reads": list(declared.get("reads") or ()), "writes": list(declared.get("writes") or ())}
    return None
