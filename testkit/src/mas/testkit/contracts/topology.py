#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The topology conformance kit.

A topology expands a named shape over the agents of a roster: ``plan(agents, params)`` gives the agents each agent
may reach (``peers``), the named groups it publishes and a default entry agent. It is a pure function of its two
arguments, because mas-ctl expands it at deploy time and a different answer the second time would wire a different
system. The channels it draws may name only agents the roster declares, the plan must be exactly what the channels
let through (no hidden extra reach), params that do not fit the roster are refused with a ``TopologyError`` before
anything is wired, and a shape that claims a property (connected, a tree, a bounded degree) must have it at every
roster size.

A shape that needs params is given them through ``params``: a function from the roster to the params of a valid
manifest. ``guarantees`` lists the properties the shape claims, from: ``connected`` (every agent can be reached
from any other, ignoring direction), ``tree`` (connected and acyclic, ignoring direction), ``symmetric`` (whoever
reaches an agent is reached back), ``degree<=K`` (no agent has more than K peers whatever the roster size),
``linear`` (no agent chooses whom to hand over to: each agent reaches at most one other, each is reached
by at most one, and handing over never comes back).

Run it from the command line, ``mas-ctl verify --plugin topology star``, or in pytest::

    class TestMyShape(TopologyConformance):
        plugin_class = MyShape
        guarantees = ("connected",)
"""

from __future__ import annotations

import copy
import itertools
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.library.standard.lib.topology import Channel, Plan, TopologyError
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class TopologySubject:
    make: Callable[[], Any]
    name: str
    params: Callable[[list[str]], dict] | None = None
    """The params of a valid manifest over a roster; ``None`` means the shape takes none."""
    guarantees: tuple[str, ...] = ()
    """Properties the shape claims at every roster size (see the module docstring). What the plugin itself declares in
    its ``guarantees`` class attribute is claimed too."""

    @property
    def claims(self) -> tuple[str, ...]:
        """Every claim to check: the subject's own, then the plugin's declared ones."""
        try:
            declared = tuple(getattr(self.make(), "guarantees", ()) or ())
        except Exception:  # noqa: BLE001 - a shape that needs params is built by the checks that give them
            declared = ()
        return tuple(dict.fromkeys((*self.guarantees, *declared)))

    min_agents: int = 1
    """The smallest roster a manifest of this shape can be written for (a list of links needs two agents)."""

    def topology(self) -> Any:
        return self.make()

    def for_roster(self, agents: list[str]) -> dict:
        return copy.deepcopy(self.params(list(agents))) if self.params else {}


def _roster(n: int) -> list[str]:
    return [f"agent-{i}" for i in range(n)]


_ROSTERS = [_roster(n) for n in range(1, 9)] + [["é", "日本", "a b", "x/y", "with.dot"], ["zeta", "alpha", "mid"]]


def _rosters(s: TopologySubject) -> list[list[str]]:
    return [r for r in _ROSTERS if len(r) >= s.min_agents]


def _plan(s: TopologySubject, agents: list[str]) -> Plan:
    try:
        return s.topology().plan(list(agents), s.for_roster(agents))
    except Exception as exc:
        raise AssertionError(f"roster {agents[:3]}... of {len(agents)}: raised {type(exc).__name__}: {exc}") from exc


def _edges(plan: Plan) -> set[tuple[str, str]]:
    return {(a, b) for a, peers in plan.peers.items() for b in peers}


@invariant(
    "TO-01",
    "The plan names only agents of the roster: no peer, group member or entry outside it, no agent its own peer, no peer twice.",  # noqa: E501
)
def _closed(s: TopologySubject) -> None:
    for agents in _rosters(s):
        plan = _plan(s, agents)
        where = f"roster of {len(agents)}"
        known = set(agents)
        for src, peers in plan.peers.items():
            assert src in known, f"{where}: {src!r} has peers but is not in the roster"
            assert set(peers) <= known, f"{where}: {src!r} reaches {sorted(set(peers) - known)}, not in the roster"
            assert src not in peers, f"{where}: {src!r} is its own peer"
            assert len(set(peers)) == len(peers), f"{where}: {src!r} lists a peer twice"
        for group, members in plan.groups.items():
            assert members, f"{where}: the group {group!r} has no member"
            assert set(members) <= known, (
                f"{where}: the group {group!r} holds {sorted(set(members) - known)}, not in the roster"
            )
            assert group not in known, f"{where}: the group {group!r} has the id of an agent"
        assert plan.entry is None or plan.entry in known, f"{where}: the entry {plan.entry!r} is not in the roster"


@invariant(
    "TO-02",
    "The same roster and params give the same plan, from one instance and from two, and neither argument is changed.",
)
def _pure(s: TopologySubject) -> None:
    used = s.topology()
    for agents in _rosters(s):
        params = s.for_roster(agents)
        given, params_before = list(agents), copy.deepcopy(params)
        first = used.plan(given, params)
        assert given == agents and params == params_before, (
            f"roster of {len(agents)}: the roster or the params were changed"
        )
        second = used.plan(list(agents), copy.deepcopy(params))
        third = s.topology().plan(list(agents), copy.deepcopy(params))
        assert first == second, f"roster of {len(agents)}: one instance planned the same roster two ways"
        assert first == third, f"roster of {len(agents)}: two instances planned the same roster two ways"
        kept = copy.deepcopy(second)
        first.peers.setdefault("zz", []).append("zz")
        first.groups["zz"] = ["zz"]
        assert used.plan(list(agents), copy.deepcopy(params)) == kept, (
            f"roster of {len(agents)}: a plan shares its lists with the next one"
        )
    for seed in (1, 2):
        agents = _roster(6)
        params = s.for_roster(agents)
        a = s.topology().plan(agents, params)
        random.Random(seed).random()
        assert a == s.topology().plan(agents, params), "the plan depends on something other than its arguments"


@invariant(
    "TO-03",
    "The plan is exactly what the channels let through: every channel is in it with its direction, and nothing else is.",  # noqa: E501
)
def _plan_is_channels(s: TopologySubject) -> None:
    for agents in _rosters(s):
        t = s.topology()
        params = s.for_roster(agents)
        plan = t.plan(list(agents), params)
        channels = t.channels(list(agents), params)
        want = {pair for c in channels for pair in c.reaches()}
        got = _edges(plan)
        assert got == want, (
            f"roster of {len(agents)}: the plan "
            + (f"adds {sorted(got - want)[:3]}" if got - want else "")
            + (" and " if got - want and want - got else "")
            + (f"drops {sorted(want - got)[:3]}" if want - got else "")
        )


@invariant(
    "TO-04",
    "Every channel joins two declared agents, and a one-way channel is one-way: it does not let the other side answer.",
)
def _channels(s: TopologySubject) -> None:
    for agents in _rosters(s):
        t = s.topology()
        channels = t.channels(list(agents), s.for_roster(agents))
        assert isinstance(channels, list), f"roster of {len(agents)}: channels is a {type(channels).__name__}"
        for c in channels:
            assert isinstance(c, Channel), f"roster of {len(agents)}: {c!r} is not a Channel"
            assert c.a in agents and c.b in agents, (
                f"roster of {len(agents)}: the channel {c.a!r}-{c.b!r} names an agent that is not declared"
            )
        one_way = [c for c in channels if c.directed]
        for c in one_way:
            assert c.reaches() == [(c.a, c.b)], f"the one-way channel {c.a!r}->{c.b!r} reaches {c.reaches()}"


@invariant(
    "TO-05",
    "Params that do not fit the roster are refused with a TopologyError before anything is planned: no roster, a repeated agent, an unknown param, a directed that is not a boolean.",  # noqa: E501
)
def _refuses(s: TopologySubject) -> None:
    good = _roster(3)
    base = s.for_roster(good)
    cases = [
        ("no agent", [], base),
        ("an agent twice", ["a", "b", "a"], s.for_roster(["a", "b", "c"])),
        ("an unknown param", good, {**base, "__unknown__": 1}),
        ("directed that is a string", good, {**base, "directed": "yes"}),
        ("directed that is a number", good, {**base, "directed": 1}),
    ]
    for label, agents, params in cases:
        t = s.topology()
        errors = t.validate(list(agents), copy.deepcopy(params))
        assert isinstance(errors, list) and errors, f"{label}: validate found nothing wrong"
        try:
            t.plan(list(agents), copy.deepcopy(params))
        except TopologyError:
            continue
        except Exception as exc:
            raise AssertionError(f"{label}: plan raised {type(exc).__name__}: {exc}, not TopologyError") from exc
        raise AssertionError(f"{label}: plan went ahead")
    for names in (["hub", "a", "b"], ["leaves", "x"], ["first", "last"], ["group", "other"], ["a"] * 1):
        try:
            s.topology().plan(list(names), s.for_roster(names))
        except TopologyError:
            pass
        except Exception as exc:
            raise AssertionError(f"roster {names}: plan raised {type(exc).__name__}: {exc}, not TopologyError") from exc


@invariant(
    "TO-06",
    "The same manifest works at every roster size: from one agent to many it plans, with no channel for one agent alone.",  # noqa: E501
)
def _any_size(s: TopologySubject) -> None:
    for n in [n for n in (1, 2, 3, 4, 7, 16) if n >= s.min_agents]:
        plan = _plan(s, _roster(n))
        if n == 1:
            assert not _edges(plan), "one agent has peers"


def _components(agents: list[str], edges: set[tuple[str, str]]) -> int:
    parent = {a: a for a in agents}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        parent[find(a)] = find(b)
    return len({find(a) for a in agents})


@invariant(
    "TO-07", "The properties it claims hold at every roster size: connected, a tree, symmetric, a bounded degree."
)
def _guarantees(s: TopologySubject) -> None:
    for claim in s.claims:
        assert claim in ("connected", "tree", "symmetric", "linear") or claim.startswith("degree<="), (
            f"unknown claim {claim!r}"
        )
    for n in range(max(2, s.min_agents), 10):
        agents = _roster(n)
        edges = _edges(_plan(s, agents))
        undirected = {frozenset(e) for e in edges}
        for claim in s.claims:
            if claim in ("connected", "tree"):
                assert _components(agents, edges) == 1, (
                    f"{claim}: with {n} agents the plan is in {_components(agents, edges)} pieces"
                )
            if claim == "tree":
                assert len(undirected) == n - 1, f"tree: with {n} agents there are {len(undirected)} links, not {n - 1}"
            if claim == "symmetric":
                assert all((b, a) in edges for a, b in edges), (
                    f"symmetric: with {n} agents some agent reaches another without being reached back"
                )
            if claim.startswith("degree<="):
                limit = int(claim.removeprefix("degree<="))
                worst = max(
                    (len({b for a, b in edges if a == x} | {a for a, b in edges if b == x}) for x in agents), default=0
                )
                assert worst <= limit, f"{claim}: with {n} agents one has {worst} neighbours"


@invariant(
    "TO-08",
    "It declares what the host reads: a kind, the params it takes, and takes every param its own manifest uses.",
)
def _declared(s: TopologySubject) -> None:
    t = s.topology()
    assert isinstance(getattr(t, "kind", None), str) and t.kind, "no kind"
    allowed = getattr(t, "allowed", None)
    assert isinstance(allowed, frozenset) and all(isinstance(a, str) for a in allowed), (
        "allowed is not a frozenset of names"
    )
    used = set(s.for_roster(_roster(3)))
    assert used <= allowed, f"its own manifest uses {sorted(used - allowed)}, which it does not list in allowed"
    for r in itertools.islice(_rosters(s), 3):
        assert not t.validate(list(r), s.for_roster(r)), (
            f"its own manifest is refused over {r}: {t.validate(list(r), s.for_roster(r))}"
        )


def _edit_rosters(s: TopologySubject) -> list[tuple[str, list[str], list[str]]]:
    """``(what changed, before, after)``: an agent leaves, joins, is replaced, the roster is reordered or shrinks."""
    out: list[tuple[str, list[str], list[str]]] = []
    for n in (3, 4, 6):
        base = _roster(n)
        out += [
            ("the first agent leaves", base, base[1:]),
            ("the last agent leaves", base, base[:-1]),
            ("a middle agent leaves", base, base[: n // 2] + base[n // 2 + 1 :]),
            ("an agent joins at the end", base, [*base, "newcomer"]),
            ("an agent joins at the start", base, ["newcomer", *base]),
            ("an agent is replaced", base, [*base[:-1], "other"]),
            ("the roster is reversed", base, base[::-1]),
        ]
    return [(w, b, a) for w, b, a in out if len(b) >= s.min_agents and len(a) >= s.min_agents]


@invariant(
    "TO-09",
    "A roster that changes is planned again from scratch: after an agent leaves, joins or is replaced, one instance "
    "plans as a fresh one, no agent that left is left in any channel, group or entry, and going back gives the first plan.",  # noqa: E501
)
def _reconfiguration(s: TopologySubject) -> None:
    for what, before, after in _edit_rosters(s):
        used = s.topology()
        p_before, p_after = s.for_roster(before), s.for_roster(after)
        first = used.plan(list(before), copy.deepcopy(p_before))
        changed = used.plan(list(after), copy.deepcopy(p_after))
        fresh = s.topology().plan(list(after), copy.deepcopy(p_after))
        assert changed == fresh, f"{what}: a used instance plans the new roster differently from a fresh one"
        gone = set(before) - set(after)
        names = set(changed.peers) | {p for ps in changed.peers.values() for p in ps} | set(changed.groups)
        names |= {m for ms in changed.groups.values() for m in ms} | ({changed.entry} if changed.entry else set())
        assert not (gone & names), f"{what}: {sorted(gone & names)} left the roster but is still in the plan"
        back = used.plan(list(before), copy.deepcopy(p_before))
        assert back == first, f"{what}: going back to the first roster does not give the first plan"
        joined = set(after) - set(before)
        if joined and len(after) > 1:
            assert joined & (set(changed.peers) | {p for ps in changed.peers.values() for p in ps}), (
                f"{what}: {sorted(joined)} joined and takes part in no channel"
            )


@invariant(
    "TO-10",
    "A shape that claims to be linear leaves no agent a choice of whom to hand over to: at most one peer each, at most one agent reaching each, and no way round.",  # noqa: E501
)
def _linear(s: TopologySubject) -> None:
    for agents in _rosters(s):
        plan = _plan(s, agents)
        where = f"roster of {len(agents)}"
        for a in agents:
            peers = plan.peers.get(a, [])
            assert len(peers) <= 1, f"{where}: {a!r} can hand over to {len(peers)} agents, {peers}: it chooses"
        into: dict[str, list[str]] = {}
        for a, b in _edges(plan):
            into.setdefault(b, []).append(a)
        for b, sources in into.items():
            assert len(sources) <= 1, f"{where}: {b!r} is reached by {sorted(sources)}: the line forks or joins"
        for a in agents:
            seen, here = {a}, a
            while plan.peers.get(here):
                here = plan.peers[here][0]
                assert here not in seen, f"{where}: handing over from {a!r} comes round to {here!r}: not a line"
                seen.add(here)


@invariant(
    "TO-11",
    "A shape states what it guarantees on the plugin itself (a guarantees tuple of known claims, empty if none), so the claim travels with the shape and is checked at every roster size, not only when a test author lists it.",  # noqa: E501
)
def _claims_declared(s: TopologySubject) -> None:
    plugin = s.make()
    assert hasattr(plugin, "guarantees"), (
        "the shape declares no guarantees attribute (an empty tuple says it claims none)"
    )
    declared = plugin.guarantees
    assert isinstance(declared, tuple) and all(isinstance(c, str) for c in declared), (
        f"guarantees is {declared!r}, not a tuple of claim names"
    )
    assert len(set(declared)) == len(declared), f"a claim is declared twice: {declared}"
    for claim in declared:
        assert claim in ("connected", "tree", "symmetric", "linear") or claim.startswith("degree<="), (
            f"unknown claim {claim!r}"
        )
        if claim.startswith("degree<="):
            assert claim[len("degree<=") :].isdigit(), f"the bound of {claim!r} is not a number"
    assert set(declared) <= set(s.claims), "a declared claim is not among the claims the kit checks"
    if "tree" in declared:
        assert "connected" in declared, "a tree is connected: say so"
    if "linear" in declared:
        assert "degree<=2" in declared or "tree" in declared, "a linear shape is a line: it has at most two peers each"


def declared(subject: TopologySubject) -> set[str]:
    """``claims`` when the shape guarantees any property (its ``guarantees`` attribute, or the claims the subject adds),
    and ``linear`` when one of them is ``linear``."""
    claims = subject.claims
    return ({"claims"} if claims else set()) | ({"linear"} if "linear" in claims else set())


def run_invariants(subject: TopologySubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("topology", declared(subject)))


class TopologyConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``params``, ``guarantees``), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    params: Callable[[list[str]], dict] | None = None
    guarantees: tuple[str, ...] = ()
    min_agents: int = 1

    def _subject(self) -> TopologySubject:
        assert self.plugin_class is not None, "set plugin_class"
        return TopologySubject(
            self.plugin_class,
            self.plugin_name or self.plugin_class.__name__,
            type(self).__dict__.get("params"),
            tuple(self.guarantees),
            self.min_agents,
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        rows = run_invariants(self._subject(), [inv_id])
        if not rows:
            pytest.skip("not in this plugin's contract")
        _, statement, verdict, detail = rows[0]
        assert verdict == "ok", f"{inv_id}: {statement}\n{detail}"


# ---- the registered shapes: how each one's manifest is written (its guarantees are on the plugin) --------------

REGISTERED = {
    "full_mesh": {},
    "star": {},
    "ring": {},
    "pipeline": {},
    "custom": {
        "params": lambda agents: {"links": [[a, b] for a, b in zip(agents, agents[1:], strict=False)]},
        "min_agents": 2,
    },
}


def subject_for(cls: type, plugin_name: str, params: dict) -> TopologySubject:
    """The subject of a registered shape, with the manifest and guarantees the kit knows for it."""
    spec = REGISTERED.get(plugin_name, {})
    return TopologySubject(lambda **kw: cls(**{**params, **kw}), plugin_name, **spec)
