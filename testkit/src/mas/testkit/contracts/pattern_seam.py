#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where the kernel asks a design pattern, for a kit to watch or to break.

The kernel asks a pattern in three ways (``kernel/pattern.py``: ``handle`` an event, ``evaluate`` the ledger,
``steer``).
:func:`around` puts a wrapper on any of them for the length of a ``with``: it gets the real function first, then the
arguments of the ask, so it can look at what the pattern did, answer instead, or raise. A kit uses it to observe a
pattern it does not own and to show that it notices a kernel step that fails.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

Wrapper = Callable[..., Any]  # (real ask, plugin, *the arguments of the ask)


@contextmanager
def around(*, only: Any = None, **wrappers: Wrapper) -> Iterator[None]:
    """Wrap the asks named (``handle``, ``evaluate``, ``steer``); ``only`` limits it to one plugin object."""
    from mas.runtime.kernel import pattern

    real = {name: getattr(pattern, name) for name in wrappers}  # a name the kernel does not ask by is an error here

    def ask(name: str, wrap: Wrapper) -> Callable[..., Any]:
        def asked(plugin: Any, *args: Any) -> Any:
            if only is not None and plugin is not only:
                return real[name](plugin, *args)
            return wrap(real[name], plugin, *args)

        return asked

    for name, wrap in wrappers.items():
        setattr(pattern, name, ask(name, wrap))
    try:
        yield
    finally:
        for name, fn in real.items():
            setattr(pattern, name, fn)
