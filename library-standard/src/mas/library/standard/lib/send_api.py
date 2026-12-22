#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Base class of the send APIs shipped in this library. The contract is ``mas.runtime.contracts.send_api``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, ClassVar

from mas.runtime.contracts.send_api import AddressView, Call, SendApiError

_COMMON = frozenset({"peers", "groups"})


@dataclass
class SendBase:
    """Base of the library's send APIs: checks the parameters. Set ``kind`` and ``allowed``, override the methods.

    Every send API takes ``peers`` (names or ``*`` patterns; absent: the declared peers; a name that is not a peer
    offers that agent too) and ``groups`` (``declared``, the default: the groups declared in ``spec.agency.groups``;
    ``all``: also the ones a ``count`` entry or a topology shape made; or a list of group names or patterns, exactly
    those).
    """

    kind: ClassVar[str] = ""
    allowed: ClassVar[frozenset[str]] = frozenset()
    standalone: ClassVar[bool] = False  # needs no peer: an agent with only such APIs is still wired
    params: Mapping[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.params = dict(self.params or {})
        # The addresses of the last view this entry was shown: a name in it is judged as the peer or the group it is.
        self._known_peers: frozenset[str] = frozenset()
        self._known_groups: frozenset[str] = frozenset()
        unknown = sorted(set(self.params) - self.allowed - _COMMON)
        if unknown:
            raise SendApiError(
                f"unknown parameter(s) {unknown} for send API {self.kind!r} (allowed: {sorted(self.allowed)})"
            )

        peers = self.params.get("peers")
        if peers is not None and (isinstance(peers, str) or not isinstance(peers, (list, tuple))):
            raise SendApiError(f"send API {self.kind!r}: `peers` is a list of agent names or patterns")
        self.peer_patterns = tuple(map(str, peers)) if peers is not None else None
        groups = self.params.get("groups", "declared")
        if groups in ("declared", "all"):
            self.groups: str | tuple[str, ...] = groups
        elif isinstance(groups, (list, tuple)):
            self.groups = tuple(map(str, groups))
        else:
            raise SendApiError(
                f"send API {self.kind!r}: groups is 'declared' (the default), 'all' or a list of group names"
            )

    def _peer_ok(self, address: str) -> bool:
        return self.peer_patterns is None or any(fnmatchcase(address, p) for p in self.peer_patterns)

    def _group_ok(self, address: str) -> bool:
        return isinstance(self.groups, str) or any(fnmatchcase(address, p) for p in self.groups)

    def selects(self, address: str) -> bool:
        """True when ``address`` may be one this entry offers (a peer or a group it lets through).

        A name the last view shows as a peer (and not as a group) is judged by ``peers``, and a group by ``groups``;
        a name the view does not show is judged by either (so before any view was shown, an address passes when
        ``peers`` or ``groups`` lets it through).
        """
        peer, group = address in self._known_peers, address in self._known_groups
        if peer and not group:
            return self._peer_ok(address)
        if group and not peer:
            return self._group_ok(address)
        return self._peer_ok(address) or self._group_ok(address)

    def remember(self, view: AddressView) -> None:
        """Keep the addresses of ``view`` (the engine shows it before every call) for :meth:`selects`."""
        self._known_peers = frozenset((*view.peers, *view.others))
        self._known_groups = frozenset((*view.groups, *view.generated))

    def select(self, view: AddressView) -> AddressView:
        """``view`` as this entry offers it: its ``peers`` and its ``groups``."""
        self.remember(view)
        if self.peer_patterns is None and self.groups == "declared":
            return view
        peers = (
            view.peers
            if self.peer_patterns is None
            else tuple(p for p in (*view.peers, *view.others) if self._peer_ok(p))
        )
        groups = {**view.groups, **view.generated}
        if self.groups == "declared":
            groups = dict(view.groups)
        elif self.groups != "all":
            groups = {g: m for g, m in groups.items() if self._group_ok(g)}
        shown = {*peers, *groups}
        return AddressView(peers, groups, {a: d for a, d in view.descriptions.items() if a in shown}, view.others)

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
