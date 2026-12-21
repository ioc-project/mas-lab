#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""No output cap is invented: unset stays unset, a configured one is passed through."""

from __future__ import annotations

import inspect

from mas.runtime.contracts.llm_provider import LLMProvider


def test_no_provider_signature_hardcodes_a_cap() -> None:
    # Kills: `max_tokens: int = 2000` cutting every agent that sets no limit.
    for fn in (LLMProvider.achat_completion,):
        assert inspect.signature(fn).parameters["max_tokens"].default is None


def test_unset_stays_unset_and_a_ceiling_or_overlay_still_restricts() -> None:
    from mas.library.standard.lib.llm.output_limits import resolve_output_limits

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
