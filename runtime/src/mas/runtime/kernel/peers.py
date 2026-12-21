#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The peer states of the kernel in one cell, moved by one function that reads ``peers.yaml``.

The model, the tool, the context, the memory, the session, the transport, the control pipeline, the in-flight kind,
the observer and the governance each have a state that the telemetry shows and a few rules read. They are not
independent machines: what one does to another is a rule of the table, not a call in the code. :class:`Peers` is the
value; :func:`step` is the only function that makes a new one from an old one and an event of the table.

``QProduct`` keeps one property per field (read and write) so that a design pattern written for the first plugin API
keeps working; the kernel itself names events.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple

from mas.runtime.kernel.types import (
    CtxState,
    MemoryState,
    ModelState,
    SessionState,
    ToolState,
    TransportState,
)

TABLE_FILE = Path(__file__).with_name("peers.yaml")


class Peers(NamedTuple):
    """The ten peer states. A value: a step returns a new one, never changes this one."""

    model: ModelState = ModelState.IDLE
    tool: ToolState = ToolState.IDLE
    ctx: CtxState = CtxState.IDLE
    memory: MemoryState = MemoryState.IDLE
    session: SessionState = SessionState.IDLE
    transport: TransportState = TransportState.IDLE
    control_phase: str = "IDLE"
    inflight_kind: str = "NONE"
    obs_state: str = "IDLE"
    gov_state: str = "IDLE"

    def __copy__(self) -> Peers:
        return self

    def __deepcopy__(self, memo: dict) -> Peers:
        return self  # nothing in it can change: a snapshot may share it


DEFAULT = Peers()
_ENUMS: dict[str, type] = {
    "model": ModelState,
    "tool": ToolState,
    "ctx": CtxState,
    "memory": MemoryState,
    "session": SessionState,
    "transport": TransportState,
}
# (field position, the values that satisfy it, negated) and (argument name, the values, negated). The values are a
# tuple, not a set: a state is an enum, whose hash is a Python function, and a guard names one value or a few.
_Guard = tuple[Any, tuple, bool]
_Row = tuple[tuple[_Guard, ...], tuple[_Guard, ...], tuple[tuple[int, Any], ...]]
_Event = tuple[frozenset, tuple[_Row, ...]]
_table: dict[str, _Event] = {}


def _value(field: str, raw: Any, domain: list[str]) -> Any:
    if str(raw) not in domain:
        raise ValueError(f"peers.yaml: {raw!r} is not a value of {field} ({domain})")
    return _ENUMS[field](raw) if field in _ENUMS else str(raw)


def _compile(data: dict) -> dict[str, _Event]:
    index = {name: i for i, name in enumerate(Peers._fields)}
    domains: dict[str, list[str]] = {}
    if set(data["fields"]) != set(index):
        raise ValueError("peers.yaml: its fields are not the fields of Peers")
    for name, spec in data["fields"].items():
        domains[name] = [str(v) for v in spec["domain"]]
        if name in _ENUMS and domains[name] != [m.value for m in _ENUMS[name]]:
            raise ValueError(f"peers.yaml: the domain of {name} is not the states of {_ENUMS[name].__name__}")
        if _value(name, spec["init"], domains[name]) != getattr(DEFAULT, name):
            raise ValueError(f"peers.yaml: the initial {name} is not the default of Peers")
    out: dict[str, _Event] = {}
    for event, body in data["events"].items():
        args = frozenset(body.get("args", ()))
        rows: list[_Row] = []
        for row in body["rows"]:
            on_state: list[_Guard] = []
            on_args: list[_Guard] = []
            for key, want in (row.get("when") or {}).items():
                negated = isinstance(want, dict)
                wanted = want["not"] if negated else want
                values = wanted if isinstance(wanted, list) else [wanted]
                if key in index:
                    on_state.append((index[key], tuple(_value(key, v, domains[key]) for v in values), negated))
                elif key in args:
                    on_args.append((key, tuple(values), negated))
                else:
                    raise ValueError(f"peers.yaml: event {event} reads {key}, which is neither a field nor an argument")
            sets = tuple((index[k], _value(k, v, domains[k])) for k, v in row["set"].items())
            rows.append((tuple(on_state), tuple(on_args), sets))
        out[event] = (args, tuple(rows))
    return out


def _load() -> None:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    _table.update(_compile(safe_yaml_load(TABLE_FILE.read_text(encoding="utf-8"))))


def events() -> frozenset[str]:
    """The names of the events of the table."""
    if not _table:
        _load()
    return frozenset(_table)


def step(peers: Peers, event: str, **args: Any) -> Peers:
    """The peers after ``event`` (with the arguments it names): every row of it whose ``when`` holds, read on ``peers``.

    Returns ``peers`` itself when no row holds. An event the table does not have, or an argument it does not name or
    that is missing, is an error (``KeyError`` / ``TypeError``), never a silent no-op.
    """
    if not _table:
        _load()
    declared, rows = _table[event]
    if (args or declared) and args.keys() != declared:
        raise TypeError(f"peers event {event!r} takes {sorted(declared)}, got {sorted(args)}")
    new: list | None = None
    for on_state, on_args, sets in rows:
        for at, values, negated in on_state:
            if (peers[at] in values) == negated:
                break
        else:
            for name, values, negated in on_args:
                if (args[name] in values) == negated:
                    break
            else:
                if new is None:
                    new = list(peers)
                for at, value in sets:
                    new[at] = value
    return peers if new is None else Peers(*new)
