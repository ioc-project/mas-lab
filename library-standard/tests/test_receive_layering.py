#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Links must not import ctl. The default receive API plugin is on-delegation."""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.plugins.agentcomm import local, local_group
from mas.library.standard.plugins.system_tools.inbox import InboxPlugin
from mas.runtime.system_plugins import SessionContext


def test_in_process_links_do_not_import_ctl() -> None:
    for module in (local, local_group):
        text = Path(module.__file__).read_text()
        assert "mas.ctl" not in text, f"{module.__name__} imports ctl"


def test_reply_is_listed_only_for_a_queueing_activation() -> None:
    session = SessionContext()
    assert not InboxPlugin.should_load({}, {}, session=session)
    assert not InboxPlugin.should_load({"communication": {"receive_api": "on-delegation"}}, {}, session=session)
    assert not InboxPlugin.should_load(
        {"communication": {"receive_api": {"type": "on-delegation", "params": {"when_busy": "queue"}}}},
        {},
        session=session,
    )
    assert InboxPlugin.should_load({"communication": {"receive_api": "inbox"}}, {}, session=session)
    assert InboxPlugin.should_load({"communication": {"receive_api": "hybrid"}}, {}, session=session)
    named = InboxPlugin().make_instance(SessionContext(spec={"communication": {"receive_api": "inbox"}}))
    assert {row["name"] for row in named.on_collect_tools()} == {"reply"}
    tool_reads = InboxPlugin().make_instance(SessionContext(spec={"communication": {"receive_api": "tool"}}))
    assert {row["name"] for row in tool_reads.on_collect_tools()} == {
        "reply",
        "read_inbox",
        "peek_inbox",
    }


def test_changelog_has_no_conflict_markers() -> None:
    text = Path(__file__).resolve().parents[2].joinpath("CHANGELOG.md").read_text()
    for marker in ("<<<<<<<", ">>>>>>>", "|||||||"):
        assert marker not in text, f"CHANGELOG.md still has {marker}"


def _env(i: str, priority: str | None = None):
    from mas.runtime.boundary.receive_api import Envelope

    fields = {} if priority is None else {"x.priority": priority}
    return Envelope(id=i, session="s", sender="a", recipient="b", sent_at=0.0, body=i, fields=fields)


def test_priority_places_a_waiting_message_by_rank_and_keeps_arrival_order() -> None:
    from mas.library.standard.plugins.receive_api.priority import Priority
    from mas.runtime.boundary.receive_api import InboxView

    plugin = Priority()
    view = InboxView(
        depth=3, oldest_age_s=0.0, pending=(_env("hi", "5"), _env("mid", "2"), _env("none"), _env("bad", "x"))
    )
    assert plugin.place(_env("urgent", "9"), view) == 0  # ahead of everything
    assert plugin.place(_env("same", "5"), view) == 1  # equal rank waits behind the one already there
    assert plugin.place(_env("low", "1"), view) == 2  # behind rank 5 and 2
    assert plugin.place(_env("plain"), view) == 4  # rank 0 goes last (unparsable counts as 0)
    assert Priority(field="x.rank")._rank(_env("a", "3")) == 0  # reads only its own field
