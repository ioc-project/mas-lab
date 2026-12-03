#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The topology shapes: who each agent reaches, the groups and entry a shape publishes, and what it refuses."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.topology import Channel, TopologyError
from mas.library.standard.plugins.topology.shapes import Custom, FullMesh, Pipeline, Ring, Star

ROSTER = ["boss", "a", "b", "c"]


def _plan(shape, params=None, roster=ROSTER):
    return shape().plan(roster, params or {})


ROWS = [
    # shape, params, peers, groups, entry
    (
        FullMesh,
        {},
        {x: [y for y in ROSTER if y != x] for x in ROSTER},
        {},
        None,
    ),
    (Star, {}, {"boss": ["a", "b", "c"]}, {"hub": ["boss"], "leaves": ["a", "b", "c"]}, "boss"),
    (
        Star,
        {"hub": "b", "directed": False},
        {"b": ["boss", "a", "c"], "boss": ["b"], "a": ["b"], "c": ["b"]},
        {"hub": ["b"], "leaves": ["boss", "a", "c"]},
        "b",
    ),
    (
        Ring,
        {},
        {"boss": ["a", "c"], "a": ["boss", "b"], "b": ["a", "c"], "c": ["b", "boss"]},
        {},
        "boss",
    ),
    (Ring, {"directed": True}, {"boss": ["a"], "a": ["b"], "b": ["c"], "c": ["boss"]}, {}, "boss"),
    (
        Pipeline,
        {"order": ["c", "a", "boss", "b"]},
        {"c": ["a"], "a": ["boss"], "boss": ["b"]},
        {"first": ["c"], "last": ["b"]},
        "c",
    ),
    (Pipeline, {}, {"boss": ["a"], "a": ["b"], "b": ["c"]}, {"first": ["boss"], "last": ["c"]}, "boss"),
    (Custom, {"links": [["boss", "c"], ["a", "b"]]}, {"boss": ["c"], "c": ["boss"], "a": ["b"], "b": ["a"]}, {}, None),
    (Custom, {"links": [["boss", "c"]], "directed": True}, {"boss": ["c"]}, {}, None),
]


@pytest.mark.parametrize("shape,params,peers,groups,entry", ROWS, ids=[f"{r[0].kind}-{i}" for i, r in enumerate(ROWS)])
def test_a_shape_gives_the_peers_groups_and_entry_it_documents(shape, params, peers, groups, entry) -> None:
    plan = _plan(shape, params)
    assert {k: sorted(v) for k, v in plan.peers.items()} == {k: sorted(v) for k, v in peers.items()}
    assert plan.groups == groups
    assert plan.entry == entry


def test_small_rosters_do_not_crash() -> None:
    assert _plan(Ring, roster=["x"]).peers == {}
    assert _plan(Ring, roster=["x", "y"]).peers == {"x": ["y"], "y": ["x"]}
    one = _plan(Star, roster=["x"])
    assert one.peers == {} and one.groups == {"hub": ["x"]} and one.entry == "x"
    assert _plan(Pipeline, roster=["x"]).groups == {}


@pytest.mark.parametrize(
    "shape,params,roster,needle",
    [
        (Star, {}, [], "at least one agent"),
        (Pipeline, {}, [], "at least one agent"),
        (Star, {"hubb": "boss"}, ROSTER, "unknown parameter"),
        (FullMesh, {"hub": "boss"}, ROSTER, "unknown parameter"),
        (Star, {"directed": "false"}, ROSTER, "directed must be true or false"),
        (Ring, {"directed": 1}, ROSTER, "directed must be true or false"),
        (Star, {"hub": "ghost"}, ROSTER, "not in the roster"),
        (Pipeline, {"order": ["a"]}, ROSTER, "every agent of the roster exactly once"),
        (Custom, {}, ROSTER, "needs links"),
        (Custom, {"links": [["boss", "ghost"]]}, ROSTER, "not in the roster"),
        (Custom, {"links": [["a", "a"]]}, ROSTER, "to itself"),
        (Custom, {"links": "boss-a"}, ROSTER, "needs links"),
        (Ring, {}, ["a", "a"], "names an agent twice"),
    ],
)
def test_a_shape_that_does_not_fit_is_a_topology_error(shape, params, roster, needle) -> None:
    with pytest.raises(TopologyError, match=needle):
        shape().plan(roster, params)


def test_a_group_a_shape_publishes_cannot_take_an_agent_id() -> None:
    with pytest.raises(TopologyError, match="group 'leaves'.*agent 'leaves'"):
        _plan(Star, roster=["boss", "leaves", "a"])


def test_a_group_with_no_member_is_refused() -> None:
    class Hollow(FullMesh):
        kind = "hollow"

        def groups(self, agents, params):
            return {"nobody": []}

    with pytest.raises(TopologyError, match="'nobody' with no member"):
        Hollow().plan(ROSTER, {})


def test_a_channel_cannot_join_an_agent_to_itself() -> None:
    with pytest.raises(TopologyError):
        Channel("a", "a")
