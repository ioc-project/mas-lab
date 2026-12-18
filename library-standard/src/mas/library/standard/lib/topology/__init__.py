#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A topology: which agents may reach which, as a plugin with a small contract.

A manifest names a shape (``spec.topology: {kind: star, params: {hub: boss}}``) instead of listing every link.
A ``topology`` plugin expands the shape over the agents of the roster into channels, may publish named groups
of agents (``hub``, ``leaves``) and a default entry agent, and rejects parameters it does not know. Everything
here is a pure function of its arguments: no I/O, no clock, no global state.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

TOPOLOGY_TYPE = "topology"


class TopologyError(ValueError):
    """The parameters of a topology do not fit its roster."""


@dataclass(frozen=True)
class Channel:
    """A link between two agents: ``a`` reaches ``b``, and ``b`` reaches ``a`` unless ``directed``."""

    a: str
    b: str
    directed: bool = False

    def __post_init__(self) -> None:
        if self.a == self.b:
            raise TopologyError(f"a channel joins an agent to itself: {self.a!r}")

    def reaches(self) -> list[tuple[str, str]]:
        """The ordered pairs ``(from, to)`` this channel lets through."""
        return [(self.a, self.b)] if self.directed else [(self.a, self.b), (self.b, self.a)]


@dataclass
class Plan:
    """What a topology gives mas-ctl: the agents each agent reaches, the groups it publishes, a default entry."""

    peers: dict[str, list[str]] = field(default_factory=dict)
    groups: dict[str, list[str]] = field(default_factory=dict)
    entry: str | None = None


class Topology:
    """The contract a ``topology`` plugin implements: set ``kind``, ``allowed``, override ``channels``.

    ``params`` is the ``params`` mapping of the manifest. An unknown key, or a ``directed`` that is not a
    boolean, is an error, so a typo cannot pass silently.
    """

    kind: ClassVar[str] = ""
    #: The parameter names the shape reads.
    allowed: ClassVar[frozenset[str]] = frozenset()
    #: The properties the shape guarantees at every roster size: "connected", "tree", "symmetric", "linear" or
    #: "degree<=N". Empty: it guarantees none. The conformance kit checks the ones listed here.
    guarantees: ClassVar[tuple[str, ...]] = ()

    def channels(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[Channel]:
        raise NotImplementedError

    def groups(self, agents: Sequence[str], params: Mapping[str, Any]) -> dict[str, list[str]]:
        """Named groups the shape publishes (``hub``, ``leaves``). Default: none."""
        return {}

    def entry(self, agents: Sequence[str], params: Mapping[str, Any]) -> str | None:
        """The agent that receives the user request when the manifest names none. Default: no opinion."""
        return None

    def check(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[str]:
        """Errors specific to this shape (the roster is non-empty and its names are unique when this runs)."""
        return []

    def validate(self, agents: Sequence[str], params: Mapping[str, Any]) -> list[str]:
        """Every reason the shape cannot be expanded over this roster. Empty when the parameters fit."""
        if not agents:
            return [f"topology {self.kind!r} needs at least one agent in spec.agency.agents"]
        errors: list[str] = []
        if len(set(agents)) != len(agents):
            errors.append("the roster names an agent twice")
        unknown = sorted(set(params) - self.allowed)
        if unknown:
            errors.append(
                f"unknown parameter(s) {unknown} for topology {self.kind!r} (allowed: {sorted(self.allowed)})"
            )
        if "directed" in params and not isinstance(params["directed"], bool):
            errors.append(f"directed must be true or false, got {params['directed']!r}")
        return errors or self.check(agents, params)

    def plan(self, agents: Sequence[str], params: Mapping[str, Any] | None = None) -> Plan:
        """Validate, then expand: the peers of each agent, the published groups, the default entry."""
        params = params or {}
        errors = self.validate(agents, params)
        if errors:
            raise TopologyError("; ".join(errors))
        peers: dict[str, list[str]] = {}
        for channel in self.channels(list(agents), params):
            for src, dst in channel.reaches():
                if dst not in peers.setdefault(src, []):
                    peers[src].append(dst)
        groups = self.groups(list(agents), params)
        for name, members in groups.items():
            if not members:
                raise TopologyError(f"topology {self.kind!r} publishes the group {name!r} with no member")
            if name in agents:
                raise TopologyError(
                    f"topology {self.kind!r} publishes the group {name!r}, which is also the id of the agent {name!r}"
                )
        return Plan(peers=peers, groups=groups, entry=self.entry(list(agents), params))
