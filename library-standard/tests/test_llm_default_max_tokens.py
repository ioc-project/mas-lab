#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""No output cap is invented: unset stays unset, a configured one is passed through."""

from __future__ import annotations

import inspect

from mas.library.standard.plugins.llm.cache import CacheLLMProvider
from mas.runtime.registry.llm_provider_protocol import LLMProvider


class _Recorder:
    def __init__(self) -> None:
        self.kwargs: dict = {}

    async def achat_completion(self, **kwargs):
        self.kwargs = kwargs
        return {"role": "assistant", "content": "ok"}


def test_no_provider_signature_hardcodes_a_cap() -> None:
    # Kills: `max_tokens: int = 2000` cutting every agent that sets no limit.
    for fn in (LLMProvider.achat_completion, CacheLLMProvider.achat_completion):
        assert inspect.signature(fn).parameters["max_tokens"].default is None


async def test_cache_wrapper_sends_no_cap_when_none_is_set(tmp_path) -> None:
    inner = _Recorder()
    provider = CacheLLMProvider(inner, cache_path=tmp_path / "c.json")
    await provider.achat_completion(model="m", messages=[{"role": "user", "content": "q"}])
    assert inner.kwargs.get("max_tokens") is None


async def test_cache_wrapper_passes_a_configured_cap(tmp_path) -> None:
    inner = _Recorder()
    provider = CacheLLMProvider(inner, cache_path=tmp_path / "c.json")
    await provider.achat_completion(model="m", messages=[{"role": "user", "content": "q"}], max_tokens=300)
    assert inner.kwargs["max_tokens"] == 300


def test_unset_stays_unset_and_a_ceiling_or_overlay_still_restricts() -> None:
    from mas.runtime.engine.llm_output_limits import resolve_output_limits

    manifest = {"spec": {"models": [{"id": "main", "name": "some-model"}]}}
    assert resolve_output_limits(manifest, model="some-model", env={}).budget is None
    capped = resolve_output_limits(
        {"spec": {"models": [{"id": "main", "name": "some-model", "max_tokens": 50000}]}},
        model="some-model",
        generation={"max_output_tokens": 1000},
        env={},
    )
    assert capped.budget == 1000  # a hardened infra ceiling wins over a bigger setting
    overlay = resolve_output_limits(
        {"spec": {"models": [{"id": "main", "name": "some-model", "max_tokens": 4096}]}}, model="some-model", env={}
    )
    assert overlay.budget == 4096
