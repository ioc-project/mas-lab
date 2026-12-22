#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run at its executor.timeout is cancelled: its model call stops and no more work is done after it."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from mas.ctl.benchmark.runner import MasBenchRunner
from mas.ctl.executor.stacks import ChainHandles
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.config import KernelConfig


class _SlowLlm:
    """A model that takes far longer than the run may last."""

    kind = "openai"

    def __init__(self) -> None:
        self.calls = 0
        self.cancelled = False

    async def achat_completion(self, **_kw: Any) -> dict[str, Any]:
        self.calls += 1
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return {"role": "assistant", "content": "late", "finish_reason": "stop"}

    def chat_completion(self, **_kw: Any) -> dict[str, Any]:
        raise AssertionError("the run is async")


def test_a_run_at_its_deadline_is_cancelled_and_does_no_more_work(tmp_path: Path) -> None:
    llm = _SlowLlm()
    engine = LiveLlmEngine(llm_provider=llm, use_cache=False, model="stub")
    instance = RuntimeInstance.from_parts(config=KernelConfig(agent_id="a"), engine=engine, enable_observability=False)
    config = {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "a"}, "spec": {}}
    started = time.monotonic()
    result = MasBenchRunner()._run_controller_turns(
        instance=instance,
        store=None,
        config=config,
        spec_path=tmp_path / "agent.yaml",
        output_dir=tmp_path,
        queries=["go"],
        memory_seeds=[],
        checkpoint_save=False,
        checkpoint_path=None,
        run_seed=0,
        run_deadline=started + 0.5,
    )
    assert time.monotonic() - started < 5
    assert result.status == "error" and "executor.timeout" in result.error
    assert llm.cancelled, "the model call still runs after the deadline"
    calls = llm.calls
    time.sleep(0.3)
    assert llm.calls == calls


class _BusyHost:
    def wait_quiet(self, timeout_s: float = 30.0) -> bool:
        time.sleep(timeout_s)
        return False

    def async_idle(self) -> bool:
        return False


def test_the_drain_waits_no_longer_than_the_time_left() -> None:
    chains = ChainHandles(turn_wait_s=120)
    chains.hosts["a"] = _BusyHost()
    started = time.monotonic()
    try:
        chains.drain(timeout_s=0.2)
    except Exception as exc:
        assert "did not drain" in str(exc)
    assert time.monotonic() - started < 2


def test_the_trace_end_event_carries_the_timeout(tmp_path: Path, monkeypatch) -> None:
    import mas.ctl.benchmark.runner as runner_mod

    ends: list[tuple] = []
    real = runner_mod.close_observability
    monkeypatch.setattr(runner_mod, "close_observability", lambda c, *o: (ends.append(o), real(c, *o)))
    llm = _SlowLlm()
    engine = LiveLlmEngine(llm_provider=llm, use_cache=False, model="stub")
    instance = RuntimeInstance.from_parts(config=KernelConfig(agent_id="a"), engine=engine, enable_observability=False)
    config = {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "a"}, "spec": {}}
    result = MasBenchRunner()._run_controller_turns(
        instance=instance,
        store=None,
        config=config,
        spec_path=tmp_path / "agent.yaml",
        output_dir=tmp_path,
        queries=["go"],
        memory_seeds=[],
        checkpoint_save=False,
        checkpoint_path=None,
        run_seed=0,
        run_deadline=time.monotonic() + 0.3,
    )
    assert result.status == "error"
    assert ends and ends[0][0] == "timeout" and "executor.timeout" in ends[0][1]
