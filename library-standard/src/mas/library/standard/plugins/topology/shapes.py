#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Built-in topologies: full mesh, star, ring, pipeline, custom.

Agents are taken in roster order. A shape that needs a named agent (``hub``) reads it from ``params``; without
one it uses the first agent, so the same manifest works at any roster size.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from mas.library.standard.lib.topology import Channel, Topology, TopologyError


def _hub(agents: Sequence[str], params: Mapping[str, Any]) -> str:
    return str(params.get("hub") or agents[0])


def _order(agents: Sequence[str], params: Mapping[str, Any]) -> list[str]:
    order = params.get("order")
    return [str(a) for a in order] if isinstance(order, list) else list(agents)


class FullMesh(Topology):
    """Every agent reaches every other, one channel per pair."""

    kind: ClassVar[str] = "full_mesh"
    guarantees: ClassVar[tuple[str, ...]] = ("connected", "symmetric")
    """What holds at every roster size: read by the conformance kit."""
    allowed: ClassVar[frozenset[str]] = frozenset({"group"})

    def groups(self, agents: Sequence[str], params: Mapping[str, Any]) -> dict[str, list[str]]:
        """With ``group: <name>``, publish every agent under that name so one send reaches all the others."""
        name = params.get("group")
        return {str(name): list(agents)} if name and len(agents) > 1 else {}

    def channels(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[Channel]:
        return [Channel(a, b) for i, a in enumerate(agents) for b in agents[i + 1 :]]


class Star(Topology):
    """One hub and the other agents as leaves. The hub reaches the leaves; ``directed: false`` lets leaves answer."""

    kind: ClassVar[str] = "star"
    guarantees: ClassVar[tuple[str, ...]] = ("connected", "tree")
    """What holds at every roster size: read by the conformance kit."""
    allowed: ClassVar[frozenset[str]] = frozenset({"hub", "directed"})

    def check(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[str]:
        hub = params.get("hub")
        return [f"hub {hub!r} is not in the roster"] if hub and hub not in agents else []

    def channels(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[Channel]:
        hub = _hub(agents, params)
        return [Channel(hub, a, directed=params.get("directed", True)) for a in agents if a != hub]

    def groups(self, agents: Sequence[str], params: Mapping[str, Any]) -> dict[str, list[str]]:
        hub = _hub(agents, params)
        leaves = [a for a in agents if a != hub]
        return {"hub": [hub], **({"leaves": leaves} if leaves else {})}

    def entry(self, agents: Sequence[str], params: Mapping[str, Any]) -> str | None:
        return _hub(agents, params)


class Ring(Topology):
    """Each agent joined to the next, the last to the first.

    A ring is symmetric by default: every agent reaches both neighbours. ``directed: true`` makes it a one-way
    loop: each agent reaches only the next. Two agents make one channel (two one-way channels when directed),
    one agent none.
    """

    kind: ClassVar[str] = "ring"
    guarantees: ClassVar[tuple[str, ...]] = ("connected", "symmetric", "degree<=2")
    """What holds at every roster size: read by the conformance kit."""
    allowed: ClassVar[frozenset[str]] = frozenset({"directed"})

    def channels(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[Channel]:
        n = len(agents)
        if n < 2:
            return []
        if params.get("directed", False):
            return [Channel(agents[i], agents[(i + 1) % n], directed=True) for i in range(n)]
        if n == 2:
            return [Channel(agents[0], agents[1])]
        return [Channel(agents[i], agents[(i + 1) % n]) for i in range(n)]

    def entry(self, agents: Sequence[str], params: Mapping[str, Any]) -> str | None:
        return agents[0] if agents else None


class Pipeline(Topology):
    """A path: each agent hands over to the next, in roster order or in ``order``."""

    kind: ClassVar[str] = "pipeline"
    guarantees: ClassVar[tuple[str, ...]] = ("connected", "tree", "degree<=2", "linear")
    """What holds at every roster size: read by the conformance kit."""
    allowed: ClassVar[frozenset[str]] = frozenset({"order", "directed"})

    def check(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[str]:
        order = params.get("order")
        if order is not None and (not isinstance(order, list) or sorted(map(str, order)) != sorted(agents)):
            return ["order must list every agent of the roster exactly once"]
        return []

    def channels(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[Channel]:
        order = _order(agents, params)
        directed = params.get("directed", True)
        return [Channel(order[i], order[i + 1], directed=directed) for i in range(len(order) - 1)]

    def groups(self, agents: Sequence[str], params: Mapping[str, Any]) -> dict[str, list[str]]:
        order = _order(agents, params)
        return {"first": [order[0]], "last": [order[-1]]} if len(order) > 1 else {}

    def entry(self, agents: Sequence[str], params: Mapping[str, Any]) -> str | None:
        return _order(agents, params)[0]


class Custom(Topology):
    """The channels written out: ``links`` is a list of ``[a, b]`` pairs, ``directed`` says whether they are one-way."""

    kind: ClassVar[str] = "custom"
    guarantees: ClassVar[tuple[str, ...]] = ("connected", "tree")
    """What holds at every roster size: read by the conformance kit."""
    allowed: ClassVar[frozenset[str]] = frozenset({"links", "directed"})

    @staticmethod
    def _links(params: Mapping[str, Any]) -> list[tuple[str, str]]:
        raw = params.get("links")
        if not isinstance(raw, list) or not raw or not all(isinstance(p, list) and len(p) == 2 for p in raw):
            raise TopologyError("custom needs links, a non-empty list of [from, to] pairs")
        return [(str(a), str(b)) for a, b in raw]

    def check(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[str]:
        try:
            links = self._links(params)
        except TopologyError as exc:
            return [str(exc)]
        errors = [
            f"link {list(p)} names an agent that is not in the roster" for p in links if not set(p) <= set(agents)
        ]
        return errors + [f"link {list(p)} joins an agent to itself" for p in links if p[0] == p[1]]

    def channels(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[Channel]:
        directed = params.get("directed", False)
        return [Channel(a, b, directed=directed) for a, b in self._links(params)]
