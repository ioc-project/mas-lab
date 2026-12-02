#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Links must not import ctl. The default activation plugin is on-delegation."""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.plugins.agentcomm import local, local_group
from mas.library.standard.plugins.system_tools.inbox import InboxPlugin
from mas.runtime.system_plugins import SessionContext


def test_in_process_links_do_not_import_ctl() -> None:
    for module in (local, local_group):
        text = Path(module.__file__).read_text()
        assert "mas.ctl" not in text, f"{module.__name__} imports ctl"


def test_post_and_reply_are_listed_only_for_a_queueing_activation() -> None:
    session = SessionContext()
    assert not InboxPlugin.should_load({}, {}, session=session)
    assert not InboxPlugin.should_load({"activation": "on-delegation"}, {}, session=session)
    assert not InboxPlugin.should_load(
        {"activation": {"type": "on-delegation", "params": {"when_busy": "queue"}}},
        {},
        session=session,
    )
    assert InboxPlugin.should_load({"activation": "inbox"}, {}, session=session)
    assert InboxPlugin.should_load({"activation": "hybrid"}, {}, session=session)
    named = InboxPlugin().make_instance(SessionContext(spec={"activation": "inbox"}))
    assert {row["name"] for row in named.on_collect_tools()} == {"post", "reply"}
    tool_reads = InboxPlugin().make_instance(SessionContext(spec={"activation": "tool"}))
    assert {row["name"] for row in tool_reads.on_collect_tools()} == {
        "post",
        "reply",
        "read_inbox",
        "peek_inbox",
    }


def test_changelog_has_no_conflict_markers() -> None:
    text = Path(__file__).resolve().parents[2].joinpath("CHANGELOG.md").read_text()
    for marker in ("<<<<<<<", ">>>>>>>", "|||||||"):
        assert marker not in text, f"CHANGELOG.md still has {marker}"
