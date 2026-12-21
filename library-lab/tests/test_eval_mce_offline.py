#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``offline`` parameter of ``eval_mce``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from mas.library.lab.steps.eval import mce as mce_mod


def _run(tmp_path, **config):
    step = mce_mod.EvalMceStep(name="eval-mce", config=config)
    return asyncio.run(step.execute(SimpleNamespace(scope_context=None, template_vars={}, output_dir=tmp_path)))


def test_the_offline_param_sets_the_setting_unless_the_override_is_given(tmp_path, monkeypatch):
    seen = []

    async def fake_score(self, ctx):
        seen.append(mce_mod.settings.get("MAS_MCE_OFFLINE"))
        return None

    monkeypatch.setattr(mce_mod.EvalMceStep, "_score", fake_score)
    _run(tmp_path, offline=True)
    _run(tmp_path, offline=False)
    assert seen == ["1", "0"]
    with mce_mod.settings.using({**mce_mod.settings.snapshot(), "MAS_MCE_OFFLINE": "1"}):
        _run(tmp_path, offline=False)
    assert seen[-1] == "1"
