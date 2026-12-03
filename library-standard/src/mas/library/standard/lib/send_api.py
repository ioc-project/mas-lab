#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Base class of the send APIs shipped in this library. The contract is ``mas.runtime.boundary.send_api``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, ClassVar

from mas.runtime.boundary.send_api import AddressView, Call, SendApiError


@dataclass
class SendBase:
    """Base of the library's send APIs: checks the parameters. Set ``kind`` and ``allowed``, override the methods.

    Every send API takes ``to``: the addresses (names or ``*`` patterns) of the view it offers. Absent, all of them.
    """

    kind: ClassVar[str] = ""
    allowed: ClassVar[frozenset[str]] = frozenset()
    standalone: ClassVar[bool] = False  # needs no peer: an agent with only such APIs is still wired
    params: Mapping[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.params = dict(self.params or {})
        unknown = sorted(set(self.params) - self.allowed - {"to"})
        if unknown:
            raise SendApiError(
                f"unknown parameter(s) {unknown} for send API {self.kind!r} (allowed: {sorted(self.allowed)})"
            )

        patterns = self.params.get("to")
        if patterns is not None and (
            isinstance(patterns, str) or not isinstance(patterns, (list, tuple)) or not patterns
        ):
            raise SendApiError(f"send API {self.kind!r}: `to` is a non-empty list of addresses or patterns")
        self.patterns = tuple(map(str, patterns)) if patterns is not None else None

    def selects(self, address: str) -> bool:
        """True when ``address`` is one this entry offers (``to``, names or ``*`` patterns; absent: all)."""
        return self.patterns is None or any(fnmatchcase(address, pattern) for pattern in self.patterns)

    def select(self, view: AddressView) -> AddressView:
        """``view`` restricted to the addresses this entry offers."""
        if self.patterns is None:
            return view
        return AddressView(
            tuple(p for p in view.peers if self.selects(p)),
            {g: m for g, m in view.groups.items() if self.selects(g)},
            {a: d for a, d in view.descriptions.items() if self.selects(a)},
        )

    def answer(self, name: str, arguments: Mapping[str, Any], view: AddressView) -> str | None:
        """A text answer for a call that reads the view and sends nothing (a roster); ``None`` for a send."""
        return None

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """The tools this send API offers for ``view``: ``{name, description, parameters, semantics}`` each."""
        raise NotImplementedError

    def owns(self, name: str) -> bool:
        """True when ``name`` is one of the tool names this send API executes, offered or not."""
        raise NotImplementedError

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        """The ``send`` a call of ``name`` stands for, or the refusal text to hand back to the model."""
        raise NotImplementedError
