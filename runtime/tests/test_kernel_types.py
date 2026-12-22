#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for kernel.types shared symbols and import-cycle hygiene."""

from __future__ import annotations

import importlib


def test_kernel_types_has_no_machines_import():
    mod = importlib.import_module("mas.runtime.kernel.types")
    source_path = mod.__file__
    assert source_path is not None
    text = open(source_path, encoding="utf-8").read()
    assert "mas.runtime.machines" not in text


def test_gov_state_lives_in_kernel_types():
    from mas.runtime.kernel.state import QProduct
    from mas.runtime.kernel.types import GovState, HitlHold
    from mas.runtime.machines.gov import gov_is_hitl_pending

    q = QProduct()
    q.peers = q.peers._replace(gov_state=GovState.HITL_PENDING.value)
    q.apply("holds", "open", hold=HitlHold(request_id=1))
    assert gov_is_hitl_pending(q) is True
