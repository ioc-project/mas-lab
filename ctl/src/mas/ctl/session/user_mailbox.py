#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The user mailbox: what an agent says to a user (``user`` or ``user:<id>``) with ``reply`` or a send to a user.

An answer is handed to the one listening for that address (a served caller, while its turn runs) and otherwise kept,
in order, for the run to print or the turn to hand back.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class UserMailbox:
    def __init__(self, limit: int | None = None) -> None:
        """``limit``: keep only the newest entries nobody listened for (a server that runs for long); none: keep all."""
        self.limit = limit
        self.answers: list[tuple[str, str, str]] = []  # (to, agent, text) nobody was listening for, in order
        # (to, agent, text, failure class) of what told a user that a turn failed
        self.failures: list[tuple[str, str, str, str]] = []
        self._guard = threading.Lock()
        self._listeners: dict[str, list[Callable[[str], None]]] = {}

    def say(self, to: str, agent: str, text: str, *, failed: bool = False, failure_class: str = "") -> None:
        with self._guard:
            if failed:
                self.failures.append((str(to), str(agent), str(text), failure_class))
            listeners = self._listeners.get(str(to))
            listener = listeners[-1] if listeners else None
            if listener is None:
                self.answers.append((str(to), str(agent), str(text)))
                if self.limit is not None and len(self.answers) > self.limit:
                    del self.answers[: len(self.answers) - self.limit]
        if listener is not None:
            listener(str(text))

    @contextmanager
    def listen(self, to: str, listener: Callable[[str], None]) -> Iterator[None]:
        """While open, what is said to ``to`` goes to ``listener`` (the newest one, if several) and is not kept."""
        with self._guard:
            self._listeners.setdefault(str(to), []).append(listener)
        try:
            yield
        finally:
            with self._guard:
                self._listeners[str(to)].remove(listener)
