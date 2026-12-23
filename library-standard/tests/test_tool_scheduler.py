#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from _tool_call_fakes import FakeToolBody, tool_call
from mas.library.standard.lib.llm_scheduler import SchedulerPolicy, acquire_async, release
from mas.library.standard.lib.tool_scheduler import ToolSchedulerPolicy
from mas.library.standard.plugins.infra.tool_scheduler import ToolSchedulerLayer


def _layer(tmp_path: Path, body: FakeToolBody, **params):
    groups = params.pop("groups", {"g": {"tools": ["slow"], "max_concurrent": 2}})
    return ToolSchedulerLayer.wrap(body, {"state_path": str(tmp_path / "s.json"), "groups": groups, **params})


async def _call(layer, name: str, call: int, delay: float = 0.0):
    await asyncio.sleep(delay)
    with tool_call(name, {}, call) as io:
        return await layer.ainvoke(io)


async def test_group_cap_holds_and_calls_start_in_arrival_order(tmp_path: Path) -> None:
    body = FakeToolBody()
    body.delay_s = 0.1
    layer = _layer(tmp_path, body)
    rets = await asyncio.gather(*[_call(layer, "slow", i, i * 0.01) for i in range(1, 7)])
    assert body.peak == 2
    assert body.started == [1, 2, 3, 4, 5, 6]
    assert rets[-1].queue_wait_ms > 150 and all(r.exec_ms >= 90 for r in rets)


async def test_a_tool_no_group_covers_is_not_scheduled(tmp_path: Path) -> None:
    body = FakeToolBody()
    layer = _layer(tmp_path, body)
    ret = await _call(layer, "other", 1)
    assert ret.queue_wait_ms is None and ret.exec_ms is None


async def test_per_tool_gives_each_tool_its_own_slots(tmp_path: Path) -> None:
    body = FakeToolBody()
    body.delay_s = 0.1
    layer = _layer(tmp_path, body, groups={"all": {"tools": "*", "max_concurrent": 1, "per_tool": True}})
    await asyncio.gather(_call(layer, "a", 1), _call(layer, "b", 2))
    assert body.peak == 2
    body.peak = 0
    await asyncio.gather(_call(layer, "a", 3), _call(layer, "a", 4))
    assert body.peak == 1


async def test_a_cancelled_waiter_leaves_the_line(tmp_path: Path) -> None:
    body = FakeToolBody()
    body.delay_s = 0.2
    layer = _layer(tmp_path, body, groups={"g": {"tools": ["slow"], "max_concurrent": 1}})
    first = asyncio.create_task(_call(layer, "slow", 1))
    await asyncio.sleep(0.02)
    waiter = asyncio.create_task(_call(layer, "slow", 2))
    third = asyncio.create_task(_call(layer, "slow", 3, 0.04))
    await asyncio.sleep(0.08)
    waiter.cancel()
    await asyncio.gather(first, third)
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert body.started == [1, 3]  # the cancelled call never ran and did not hold up the one behind it


async def test_a_long_call_is_reported(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    body = FakeToolBody()
    body.delay_s = 0.25
    layer = _layer(tmp_path, body, warn_after_s=0.05, warn_every_s=0.05)
    with caplog.at_level(logging.INFO, logger="mas.library.standard.plugins.infra.tool_scheduler"):
        await _call(layer, "slow", 1)
    assert any("still executing" in r.message for r in caplog.records)


async def test_queue_waiters_are_served_first_come_first_served(tmp_path: Path) -> None:
    policy = SchedulerPolicy(max_in_flight=1, state_path=tmp_path / "q.json")
    order: list[int] = []

    async def worker(n: int) -> None:
        await asyncio.sleep(n * 0.01)
        key = await acquire_async(policy=policy, bucket="b")
        order.append(n)
        await asyncio.sleep(0.03)
        release(key, policy=policy)

    await asyncio.gather(*[worker(n) for n in range(6)])
    assert order == list(range(6))


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"groups": {"g": "x"}},
        {"groups": {"g": {"tools": [], "max_concurrent": 1}}},
        {"groups": {"g": {"max_concurrent": 0}}},
    ],
)
def test_bad_params_are_refused(params) -> None:
    with pytest.raises(ValueError):
        ToolSchedulerPolicy.from_params(params)
