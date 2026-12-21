#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``directory-register`` against the ``agntcy-dir`` plugin over a directory in memory: no Directory, no network."""

from __future__ import annotations

import logging

import pytest
from library_ioa.plugins.directory import agntcy_dir
from library_ioa.plugins.directory.register import SCHEMA_VERSION, DirectoryRegisterHook, build_record
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.hooks import Binding, HookContext, RunBinding
from mas.testkit.contracts.lifecycle_hook import LifecycleHookConformance

CARD = {"name": "chair", "url": "http://127.0.0.1:9000", "skills": []}
SKILL = {"name": "natural_language_processing/text_completion", "id": 10201}


class Spy(agntcy_dir.MemoryBackend):
    """The directory in memory, and a log of what was asked of it."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def cids(self, query, limit):
        self.calls.append(("search", query))
        return super().cids(query, limit)

    def push(self, record):
        self.calls.append(("push", record["name"]))
        return super().push(record)

    def delete(self, cid):
        self.calls.append(("delete", cid))
        super().delete(cid)


@pytest.fixture
def directory(monkeypatch):
    memory = Spy()
    monkeypatch.setattr(agntcy_dir, "sdk_backend", lambda settings, timeout: memory)
    return memory


def calls(memory):
    return memory.calls


def records(memory):
    return memory.records


def params(_tmp=None, **more):
    return {"directory": {"server_address": "dir:1"}, "authors": ["me"], "skills": [SKILL], **more}


def ctx(event, hook_params, agent="chair", url="http://127.0.0.1:9000", card=CARD, log=None):
    binding = Binding(agent_id=agent, name="mas", version="2", description="a chair", a2a_url=url, card=card)
    run = RunBinding(name="mas", version="2", description="a chair", entry_agent=agent, agents=(binding,))
    return HookContext(
        event=event,
        hook_id="dir",
        params=hook_params,
        run=run,
        binding=binding,
        infra=ResolvedInfra(),
        reveal=lambda ref: "x",
        host_env={},
        log=log or logging.getLogger("t"),
    )


def test_opening_lists_the_agent_as_an_oasf_record(directory):
    hook, p = DirectoryRegisterHook(), params(None, prefix="ja-", domains=[{"name": "technology/software"}])
    hook.on("agent.opened", ctx("agent.opened", p))
    (record,) = records(directory).values()
    assert record["name"] == "ja-chair" and record["version"] == "2" and record["schema_version"] == SCHEMA_VERSION
    assert (
        record["authors"] == ["me"]
        and record["skills"] == [SKILL]
        and record["domains"] == [{"name": "technology/software"}]
    )
    assert record["locators"] == [{"type": "url", "urls": ["http://127.0.0.1:9000"]}]
    (module,) = record["modules"]
    assert module["name"] == "integration/a2a" and module["data"]["card_data"] == CARD
    assert record["created_at"].endswith("Z")


def test_closing_withdraws_the_record_and_a_close_with_no_open_does_nothing(directory):
    hook, p = DirectoryRegisterHook(), params()
    hook.on("agent.closed", ctx("agent.closed", p))
    assert calls(directory) == []
    hook.on("agent.opened", ctx("agent.opened", p))
    hook.on("agent.closed", ctx("agent.closed", p))
    assert records(directory) == {}
    hook.on("agent.closed", ctx("agent.closed", p))  # twice: nothing held any more


def test_a_record_a_killed_run_left_is_replaced_not_added_to(directory):
    p = params()
    DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", p, url="http://127.0.0.1:1"))  # never closed
    DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", p, url="http://127.0.0.1:2"))
    (record,) = records(directory).values()
    assert record["locators"][0]["urls"] == ["http://127.0.0.1:2"]


def test_the_same_event_twice_leaves_one_record(directory):
    hook, p = DirectoryRegisterHook(), params()
    hook.on("agent.opened", ctx("agent.opened", p))
    hook.on("agent.opened", ctx("agent.opened", p))
    assert len(records(directory)) == 1
    hook.on("agent.closed", ctx("agent.closed", p))
    assert records(directory) == {}


def test_an_agent_with_no_a2a_url_is_not_listed(directory, caplog):
    caplog.set_level(logging.WARNING)
    DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", params(), url=None))
    assert calls(directory) == [] and "no A2A url" in caplog.text


def test_a_record_without_a_card_has_the_locator_only(directory):
    DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", params(), card=None))
    (record,) = records(directory).values()
    assert "modules" not in record and record["locators"]


def test_dry_run_builds_the_record_and_calls_nothing(directory, caplog):
    caplog.set_level(logging.INFO)
    DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", params(None, dry_run=True)))
    assert calls(directory) == [] and "would list chair" in caplog.text


def test_the_stale_search_asks_for_the_exact_name_version_and_author(directory):
    DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", params()))
    assert calls(directory)[0] == ("search", [("name", "chair"), ("version", "2"), ("author", "me")])


def test_a_wildcard_in_the_name_never_withdraws_another_agents_record(directory):
    mine = DirectoryRegisterHook()
    mine.on("agent.opened", ctx("agent.opened", params(), agent="chair"))
    other = DirectoryRegisterHook()
    other.on("agent.opened", ctx("agent.opened", params(), agent="ch*"))  # its name is a glob for "chair"
    assert sorted(r["name"] for r in records(directory).values()) == ["ch*", "chair"]


def test_a_directory_failure_fails_the_hook_without_the_directory_text(monkeypatch):
    class Down:
        def cids(self, query, limit):
            raise ValueError("secret-detail")

    monkeypatch.setattr(agntcy_dir, "sdk_backend", lambda settings, timeout: Down())
    with pytest.raises(Exception, match="agntcy-dir search: failed") as info:
        DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", params()))
    assert "secret-detail" not in str(info.value)


def test_a_plugin_that_cannot_publish_is_refused(directory, monkeypatch):
    monkeypatch.setattr(agntcy_dir.AgntcyDir, "capabilities", frozenset({"search"}))
    with pytest.raises(Exception, match="does not support publish"):
        DirectoryRegisterHook().on("agent.opened", ctx("agent.opened", params()))


def test_check_wants_a_version_and_a_directory_that_fits_its_plugin(directory):
    hook = DirectoryRegisterHook()
    ok = RunBinding(name="mas", version="2")
    assert hook.check(ok, params()) == []
    assert hook.check(RunBinding(name="mas"), params()) == [
        "MAS field metadata.version is required (it is the record's version)"
    ]
    (problem,) = hook.check(ok, {**params(), "directory": {"nope": 1}})
    assert problem.startswith("directory $")
    assert hook.check(ok, {**params(), "plugin": "no-such"}) == ["the directory plugin 'no-such' is not installed"]


def test_build_record_leaves_taxonomy_to_the_caller():
    record = build_record(
        Binding(agent_id="a", version="1"), {"authors": ["x"], "skills": [SKILL]}, "2026-01-01T00:00:00Z"
    )
    assert record["skills"] == [SKILL] and record["description"] == "a" and "domains" not in record


class TestDirectoryRegisterConformance(LifecycleHookConformance):
    plugin_class = DirectoryRegisterHook

    @pytest.fixture(autouse=True)
    def _registry_loaded_first(self):
        """The first lookup loads the plugin registry, which reads the home folder: do it before the kit watches."""
        from mas.ctl.directory import directory_class

        directory_class("agntcy-dir")
