#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the stores of the kernel have in common: a value, and a table of the operations that make a new one.

The kernel keeps its data in four small stores (the ledger, the holds, the calls in flight, the facts). A store is not
an object that changes: it is a value (a tuple that nothing can change) and a table of operations, each a function
``(value, **arguments) -> (new value, answer)``. An operation never touches its argument and does not depend on
anything but its arguments. That is what makes a rollback cheap: a step that fails is not committed, and the value the
state held before it is still the same value.

Each store declares, for each operation, which of its fields the operation may write; ``check_writes`` holds an
operation to it (a test runs every operation of every store through it).
"""

from __future__ import annotations

from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

__all__ = ["EMPTY", "FrozenDict", "Op", "Store", "check_writes", "frozen"]


class FrozenDict(dict):
    """A dict that cannot be changed after it is made (equal to the dict of the same items, and cheap to share)."""

    __slots__ = ()

    def _refuse(self, *_args: Any, **_kwargs: Any) -> Any:
        raise TypeError("this value belongs to a store of the kernel; change it with an operation of the store")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _refuse  # type: ignore[assignment]

    def __copy__(self) -> FrozenDict:
        return self

    def __deepcopy__(self, memo: dict) -> FrozenDict:
        return self

    def __reduce__(self) -> tuple:
        return (FrozenDict, (dict(self),))

    def with_item(self, key: Any, value: Any) -> FrozenDict:
        new = dict(self)
        new[key] = value
        return FrozenDict(new)

    def without(self, *keys: Any) -> FrozenDict:
        return FrozenDict({k: v for k, v in self.items() if k not in keys}) if self else self


EMPTY = FrozenDict()


def frozen(value: Any) -> Any:
    """``value`` as a value of a store: a dict becomes a FrozenDict, a list a tuple (the first level only)."""
    if isinstance(value, FrozenDict):
        return value
    if isinstance(value, dict):
        return FrozenDict(value)
    if isinstance(value, list):
        return tuple(value)
    return value


class Op(NamedTuple):
    """One row of the table of a store: the function, the fields it may write, the answers it may give."""

    run: Callable[..., tuple[Any, Any]]
    writes: frozenset[str]
    doc: str = ""


class Store:
    """A table of operations over one value type. ``step`` is the only way to make a new value."""

    def __init__(self, name: str, value_type: type, ops: dict[str, Op]) -> None:
        self.name, self.value_type, self.ops = name, value_type, ops

    def step(self, value: Any, op: str, /, **args: Any) -> tuple[Any, Any]:
        return self.ops[op].run(value, **args)


@cache
def _table() -> dict[str, Any]:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    return safe_yaml_load(Path(__file__).with_name("stores.yaml").read_text(encoding="utf-8"))


def from_table(name: str, space: dict[str, Any]) -> Store:
    """The store ``name`` of ``stores.yaml``, its operations being the functions of the module ``space`` it names."""
    body = _table()[name]
    value_type = space[body["value"]]
    ops = {}
    for op, row in body["ops"].items():
        writes = row["writes"]
        if writes == "all":
            fields = frozenset(value_type._fields)
        elif isinstance(writes, dict):  # the facts of one scope
            fields = frozenset(n for n, scope in space["SCOPES"].items() if scope == writes["scope"])
        else:
            fields = frozenset(writes)
        ops[op] = Op(space[row["fn"]], fields, row.get("doc", ""))
    return Store(name, value_type, ops)


def check_writes(store: Store, value: Any, op: str, /, **args: Any) -> tuple[Any, Any]:
    """Run an operation and check what it did against what the table says: only declared fields changed."""
    new, answer = store.step(value, op, **args)
    changed = {f for f in value._fields if getattr(new, f) != getattr(value, f)}
    extra = changed - store.ops[op].writes
    if extra:
        raise AssertionError(f"{store.name}.{op} wrote {sorted(extra)}, declared {sorted(store.ops[op].writes)}")
    return new, answer
