#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The operator brief of a HITL request."""

from mas.ctl.ui.hitl_brief import format_hitl_choice_help
from mas.runtime.schema.hitl import HitlResolveChoice


def test_format_hitl_choice_help_dedupes_allow_schedule():
    text = format_hitl_choice_help([HitlResolveChoice.ALLOW, HitlResolveChoice.SCHEDULE, HitlResolveChoice.BLOCK])
    assert "ALLOW" in text or "SCHEDULE" in text
    assert "BLOCK" in text
    assert text.count("Run the tool now") <= 1
