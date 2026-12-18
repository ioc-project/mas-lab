#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``identity-service-badge`` hook against a fake Identity Service client: no network, no SDK."""

from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
import urllib.request
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from library_ioa.plugins.identity_service import badge as mod
from library_ioa.plugins.identity_service.badge import DID_EXT, BadgeClient, IdentityServiceBadgeHook
from mas.runtime.secrets import SecretRef
from mas.runtime.secrets.errors import SecretMissing
from mas.testkit.contracts.lifecycle_hook import LifecycleHookConformance

KEY = "app-key-canary-7"
DID = "did:key:z6MkTest"


class Fake:
    """Every client built is recorded with the card its URL served."""

    built: list[tuple[str, str]] = []
    cards: list[dict] = []
    fail: Exception | None = None

    def __init__(self, api_key: str, python: str = "", env: Any = None) -> None:
        Fake.built.append((api_key, python))

    def issue_badge(self, url: str) -> None:
        if Fake.fail:
            raise Fake.fail
        Fake.cards.append(json.load(urllib.request.urlopen(url + "/.well-known/agent-card.json")))


class Hook(IdentityServiceBadgeHook):
    client_factory = Fake


@pytest.fixture(autouse=True)
def _fresh():
    Fake.built, Fake.cards, Fake.fail = [], [], None


def _ctx(agent="chair", values=None, log=None, **binding):
    values = {"app-key-chair": KEY} if values is None else values

    def reveal(ref: SecretRef) -> str:
        if ref.name not in values:
            raise SecretMissing(ref)
        return values[ref.name]

    fields = dict(
        agent_id=agent, description="a chair", version="2", a2a_url="http://x:1", address=None, did=DID, card=None
    )
    b = SimpleNamespace(**{**fields, **binding})
    return SimpleNamespace(
        params={"prefix": "app-key-", "python": "py-x"},
        binding=b,
        reveal=reveal,
        log=log or logging.getLogger("t"),
        host_env={"H": "1"},
    )


def test_a_badge_is_issued_once_for_the_card_of_the_agent_with_its_did() -> None:
    Hook().on("agent.opened", _ctx(card={"name": "mas", "skills": [{"id": "s"}], "capabilities": {"streaming": True}}))
    assert Fake.built == [(KEY, "py-x")]
    (card,) = Fake.cards
    assert card["name"] == "chair" and card["skills"] == [{"id": "s"}] and card["capabilities"]["streaming"] is True
    assert card["capabilities"]["extensions"] == [{"uri": DID_EXT, "required": False, "params": {"did": DID}}]


def test_a_card_is_built_when_the_exposure_gave_none_and_an_old_did_is_replaced() -> None:
    ctx = _ctx(agent="w")
    ctx.params = {}
    ctx.reveal = lambda ref: KEY
    ctx.binding.a2a_url = None
    ctx.binding.address = "org/w"
    ctx.binding.card = {"capabilities": {"extensions": [{"uri": DID_EXT, "params": {"did": "old"}}]}}
    Hook().on("agent.opened", ctx)
    (card,) = Fake.cards
    assert card["url"] == "slim://org/w" and [e["params"]["did"] for e in card["capabilities"]["extensions"]] == [DID]


def test_an_agent_without_did_or_description_still_gets_a_card() -> None:
    ctx = _ctx()
    ctx.binding.did, ctx.binding.description, ctx.binding.version, ctx.binding.a2a_url = None, "", "", None
    ctx.binding.address = None
    Hook().on("agent.opened", ctx)
    (card,) = Fake.cards
    assert card["capabilities"]["extensions"] == [] and card["url"] == "slim://chair" and card["version"] == "0.1.0"


def test_the_key_never_reaches_the_log_or_an_error(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    Hook().on("agent.opened", _ctx())
    Fake.fail = ValueError(f"boom {KEY}")
    with pytest.raises(RuntimeError, match=r"badge call failed \(ValueError\)") as raised:
        Hook().on("agent.opened", _ctx())
    assert KEY not in str(raised.value) and KEY not in caplog.text
    assert raised.value.__cause__ is None


def test_a_missing_key_secret_is_a_clear_error() -> None:
    with pytest.raises(RuntimeError, match="secret 'app-key-chair'.*missing"):
        Hook().on("agent.opened", _ctx(values={}))
    assert Fake.built == []


def test_there_is_nothing_to_check_and_the_hook_blocks() -> None:
    assert Hook().check(None, {}) == [] and Hook.blocking is True and Hook.events == {"agent.opened"}


# --- the client and its child-process worker, without an SDK or a network --------------------------------------------


def test_the_client_runs_the_worker_in_isolated_mode_with_the_key_on_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return SimpleNamespace(returncode=0, stdout="true")

    monkeypatch.setattr(subprocess, "run", fake_run)
    BadgeClient(KEY, "python-x", {"A": "1"}).issue_badge("http://127.0.0.1:1")
    assert seen["cmd"][:2] == ["python-x", "-I"] and seen["cmd"][-1] == "issue_badge" and KEY not in seen["cmd"]
    assert json.loads(seen["input"]) == {"api_key": KEY, "args": {"card_url": "http://127.0.0.1:1"}}
    assert seen["env"] == {"A": "1"}


def test_a_failing_worker_is_one_value_free_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr=f"leaks {KEY}")
    )
    with pytest.raises(RuntimeError, match="'issue_badge' failed") as raised:
        BadgeClient(KEY).issue_badge("u")
    assert KEY not in str(raised.value)


def test_the_worker_issues_the_badge_through_the_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    from library_ioa.plugins.identity_service import _sdk_worker as worker

    calls = []

    class Sdk:
        def __init__(self, api_key, python="", env=None):
            calls.append(api_key)

        def issue_badge(self, url):
            calls.append(url)

    pkg = ModuleType("identityservice")
    sdk_mod = ModuleType("identityservice.sdk")
    sdk_mod.IdentityServiceSdk = Sdk
    monkeypatch.setitem(sys.modules, "identityservice", pkg)
    monkeypatch.setitem(sys.modules, "identityservice.sdk", sdk_mod)
    out = io.StringIO()
    monkeypatch.setattr(sys, "argv", ["_sdk_worker.py", "issue_badge"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"api_key": "K", "args": {"card_url": "http://u"}})))
    monkeypatch.setattr(sys, "stdout", out)
    worker.main()
    assert calls == ["K", "http://u"] and out.getvalue() == "true"


def test_the_module_does_not_import_the_sdk() -> None:
    assert "identityservice" not in vars(mod)


class TestBadgeHookKit(LifecycleHookConformance):
    """The lifecycle_hook kit against the real plugin (its example runs `true` in place of the SDK interpreter)."""

    plugin_class = IdentityServiceBadgeHook
