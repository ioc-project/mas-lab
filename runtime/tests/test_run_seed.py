#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One seed per run: it reaches the model request and the cache key."""

from __future__ import annotations

from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.driver.run_seed import bind_run_seed, current_run_seed, reset_run_seed


def _engine() -> LiveLlmEngine:
    return LiveLlmEngine(llm_provider=object(), use_cache=False, model="gpt-4o", stream=False)


def test_no_run_seed_leaves_the_model_sampling_alone() -> None:
    assert _engine().sampling.get("seed") is None


def test_run_seed_is_in_the_engine_sampling_and_resets() -> None:
    token = bind_run_seed(7)
    try:
        assert _engine().sampling.get("seed") == 7
    finally:
        reset_run_seed(token)
    assert current_run_seed() is None
    assert _engine().sampling.get("seed") is None


def test_run_seed_changes_the_cache_params() -> None:
    from mas.runtime.layers.pipeline import completion_cache_params, llm_cache_key

    keys = []
    for seed in (1, 2):
        token = bind_run_seed(seed)
        try:
            sampling = _engine().sampling.to_spec_dict()
        finally:
            reset_run_seed(token)
        keys.append(llm_cache_key("m", [], None, completion_cache_params(temperature=0.0, sampling=sampling)))
    assert keys[0] != keys[1]


def test_bench_runner_binds_the_model_seed_for_the_run(monkeypatch, tmp_path) -> None:
    from mas.ctl.benchmark.runner import ChainStartError, MasBenchRunner

    seen: list[int | None] = []

    def fake_resolve(self, **kwargs):
        seen.append(current_run_seed())
        raise ChainStartError("stop")

    monkeypatch.setattr(MasBenchRunner, "_resolve_target", fake_resolve)
    MasBenchRunner().run("q", config={}, spec_path=tmp_path / "m.yaml", output_dir=tmp_path, model_seed=9)
    MasBenchRunner().run("q", config={}, spec_path=tmp_path / "m.yaml", output_dir=tmp_path)
    assert seen == [9, None]
    assert current_run_seed() is None
