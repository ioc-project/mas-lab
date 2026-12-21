#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The seam through which the kit changes the kernel to prove its invariants can fail.

``tests/test_property_mutants.py`` breaks the kernel on purpose (a turn that never ends, a queue that is forgotten, a
pause that is ignored) and expects the invariants of a property to turn red. It does so only through the two points
named here, so a change of how the kernel runs its tables (the step of a slot or of the lifecycle becoming a pure
function of a table, say) changes this file and nothing else:

* :func:`slot_step`: how the activation slot answers one event. The step is ``step(slot, event, limit) -> output``;
  the outputs a mutant may return are :func:`slot_count` (a turn ended, others remain) and :func:`slot_drain` (the
  last turn ended: the queue is served).
* :func:`lifecycle_step`: how the kernel answers one lifecycle event. It reads the row of its table (``decide(*key)``
  returns the move); :func:`is_pause` and :func:`is_abort` say what the event is, and :func:`no_move` is a row that
  does nothing.

Each takes ``wrap(real) -> mutant`` (the mutant gets the real step to call) and is a context manager that puts the
mutant in place and takes it out again.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from typing import Any

Step = Callable[..., Any]


def _slot() -> Any:
    from mas.library.standard.lib.comm import activation

    return activation


def slot_count() -> str:
    """The output of the slot when a turn ended and others remain."""
    return str(_slot().COUNT)


def slot_drain() -> str:
    """The output of the slot when the last turn ended and the queue is served."""
    return str(_slot().DRAIN)


@contextlib.contextmanager
def slot_step(wrap: Callable[[Step], Step]) -> Iterator[None]:
    """The activation slot answers each event with ``wrap(real_step)`` instead of the real step."""
    slot = _slot().Activation
    real = slot.on
    mutant = wrap(lambda self, event, limit=None: real(self, event, limit))
    slot.on = lambda self, event, limit=None: mutant(self, event, limit)
    try:
        yield
    finally:
        slot.on = real


def is_pause(key: tuple[str, ...]) -> bool:
    return key[0] == "pause"


def is_abort(key: tuple[str, ...]) -> bool:
    return key[0] == "abort"


def no_move(key: tuple[str, ...]) -> Any:
    """A row that does nothing and says nothing: the event is taken and the kernel stays as it was."""
    from mas.runtime.kernel.control import Move

    return Move(None, (), (), f"{key[0]}.mutant")


@contextlib.contextmanager
def lifecycle_step(wrap: Callable[[Step], Step]) -> Iterator[None]:
    """The kernel answers each lifecycle event with ``wrap(real_decide)`` instead of the row its table names:
    ``decide(*key) -> Move`` where ``key`` is the event and the facts its row reads."""
    from mas.runtime.kernel import control

    real, memo = control.decide, control.memo
    control.memo = {}  # a row already decided is read first: the mutant is asked instead
    control.decide = wrap(real)
    try:
        yield
    finally:
        control.decide, control.memo = real, memo
