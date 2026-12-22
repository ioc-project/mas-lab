# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The refusals of a chat session's flags are the table ``chat_flags``; they are the ones the old checks gave."""

from __future__ import annotations

from itertools import product

import click
import pytest
from mas.ctl.session import session_flags
from mas.runtime.machines import spec


def test_the_table_keeps_its_claims():
    assert spec.check_properties(session_flags._FLAGS) == []
    assert session_flags._FLAGS.problems() == []


def _old(interactive, tty, scripted, hitl, single):
    """The three checks as they were written before the table, in order."""
    if interactive and not tty and not scripted:
        return "interactive_needs_tty"
    if hitl and not tty and not scripted:
        return "hitl_needs_tty"
    if hitl and single and scripted and not tty:
        return "hitl_single_turn"
    return "ok"


@pytest.mark.parametrize("flags", list(product([0, 1], repeat=5)))
def test_every_combination_is_refused_as_before(flags):
    interactive, tty, scripted, hitl, single = flags
    mode = "interactive" if hitl else "auto-approve"
    manifest = {"spec": {"governance": [{"sample_governance": {"hitl_on_tool": True, "hitl_mode": mode}}]}}
    expected = _old(*flags)
    run = lambda: session_flags.validate_chat_session(  # noqa: E731
        interactive=bool(interactive),
        single_turn=bool(single),
        scripted_turns=["q"] if scripted else [],
        manifest=manifest,
        is_tty=bool(tty),
    )
    if expected == "ok":
        run()
    else:
        with pytest.raises(click.UsageError, match=session_flags._REFUSALS[expected][:20]):
            run()
