#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""SpawnLedger: session spawn budget, per-branch depth, stable ids, snapshot and restore."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.system_tools.spawn_ledger import SpawnLedger


@pytest.mark.parametrize("kw", [{"max_depth": -1}, {"max_spawns": True}, {"max_depth": "2"}, {"max_spawns": -3}])
def test_bad_ceilings_are_refused(kw):
    with pytest.raises(ValueError, match="integer >= 0"):
        SpawnLedger(**kw)


def test_spawn_count_budget_refuses_past_the_ceiling():
    ledger = SpawnLedger(max_spawns=2)
    assert ledger.allow_spawn("s")
    ledger.enter("s", "a")
    ledger.enter("s", "b")
    assert ledger.spawn_count("s") == 2
    assert not ledger.allow_spawn("s")
    with pytest.raises(RuntimeError, match="over budget"):
        ledger.enter("s", "c")
    ledger.exit("s", "a")
    assert not ledger.allow_spawn("s")  # the budget counts children started, not alive
    assert ledger.allow_spawn("other")
    ledger.max_spawns = 5  # a ceiling set after construction counts
    assert ledger.allow_spawn("s")


def test_depth_is_per_branch_and_siblings_share_a_level():
    ledger = SpawnLedger(max_depth=2)
    assert ledger.allows_child_depth(0) and ledger.allows_child_depth(1) and not ledger.allows_child_depth(2)
    assert (
        not ledger.allows_child_depth(-1) and not ledger.allows_child_depth(True) and not ledger.allows_child_depth("1")
    )
    ledger.enter("s", "c1", "root")
    ledger.enter("s", "c2", "root")
    assert ledger.agent_depth("s", "c1") == ledger.agent_depth("s", "c2") == 1
    ledger.enter("s", "g1", "c1")
    assert ledger.agent_depth("s", "g1") == 2 and ledger.current_depth("s") == 2
    assert ledger.allow_spawn("s", "c2")
    assert not ledger.allow_spawn("s", "g1")
    assert ledger.agent_depth("s", "") == 0 and ledger.agent_depth("s", "unknown") == 0
    assert SpawnLedger().allows_child_depth(99)


def test_exit_releases_and_underflow_is_an_error():
    ledger = SpawnLedger()
    ledger.exit("s", "")  # nothing to release
    with pytest.raises(RuntimeError, match="underflow"):
        ledger.exit("s", "ghost")
    ledger.enter("s", "c1")
    ledger.exit("s", "c1")
    assert ledger.current_depth("s") == 0 and ledger.spawn_count("s") == 1


def test_minted_ids_are_sequential_per_parent_template():
    ledger = SpawnLedger()
    assert ledger.mint_agent_id("p", "t") == "p.t.1"
    assert ledger.mint_agent_id("p", "t") == "p.t.2"
    assert ledger.mint_agent_id("p", "u") == "p.u.1"


def test_snapshot_round_trip_and_restore_spend_keeps_ceilings():
    ledger = SpawnLedger(max_depth=3, max_spawns=9)
    ledger.enter("s", "c1", "root")
    ledger.enter("s", "c2", "c1")
    ledger.exit("s", "c1")
    ledger.mint_agent_id("root", "t")
    snap = ledger.snapshot()
    assert snap["max_depth"] == 3 and snap["spawn_count"] == {"s": 2}
    again = SpawnLedger.from_snapshot(snap)
    assert again.max_depth == 3 and again.max_spawns == 9
    assert again.spawn_count("s") == 2 and again.agent_depth("s", "c2") == 2
    assert again.mint_agent_id("root", "t") == "root.t.2"
    fresh = SpawnLedger(max_depth=1, max_spawns=100)
    fresh.restore_spend(snap)
    assert fresh.max_depth == 1 and fresh.max_spawns == 100
    assert fresh.spawn_count("s") == 2 and fresh.current_depth("s") == 2
    assert SpawnLedger.from_snapshot(None).spawn_count("s") == 0
    assert SpawnLedger.from_params({"max_depth": "2"}).max_depth == 2
    assert SpawnLedger.from_params(None).max_spawns is None
