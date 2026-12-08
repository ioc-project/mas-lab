#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One instance per (agent, context id): the first context takes the built instance, the others get new ones."""

from __future__ import annotations

from types import SimpleNamespace

from mas.ctl.executor.contexts import ContextPool


def _base(built: list[object]) -> SimpleNamespace:
    def factory() -> SimpleNamespace:
        child = SimpleNamespace(closed=0, obs_plugin_set=None)
        child.conversation_close = lambda: setattr(child, "closed", child.closed + 1)
        built.append(child)
        return child

    return SimpleNamespace(conversation_factory=factory)


def test_the_first_context_takes_the_built_instance_and_each_other_gets_its_own() -> None:
    built: list[object] = []
    base = _base(built)
    pool = ContextPool()
    assert pool.instance("d", "ctx-1", base) is base
    second = pool.instance("d", "ctx-2", base)
    assert second is not base and pool.instance("d", "ctx-2", base) is second
    assert pool.instance("d", "ctx-1", base) is base
    assert len(built) == 1


def test_a_claimed_instance_stays_with_its_context_and_new_ones_are_wired() -> None:
    built: list[object] = []
    base = _base(built)
    pool = ContextPool()
    wired: list[object] = []
    pool.claim("a", "")
    pool.wiring("a", wired.append)
    assert pool.instance("a", "", base) is base
    child = pool.instance("a", "ctx-1", base)
    assert child is not base and wired == [child]


def test_an_agent_that_cannot_be_rebuilt_keeps_one_instance_and_close_ends_the_others() -> None:
    plain = SimpleNamespace(conversation_factory=None)
    pool = ContextPool()
    assert pool.instance("x", "c1", plain) is plain and pool.instance("x", "c2", plain) is plain
    built: list[object] = []
    base = _base(built)
    pool.instance("d", "c1", base)
    child = pool.instance("d", "c2", base)
    pool.close()
    pool.close()
    assert child.closed == 1
