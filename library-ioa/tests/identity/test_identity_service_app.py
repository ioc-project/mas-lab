#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``identity-service-app`` generator against a fake Identity Service: no network, no SDK."""

from __future__ import annotations

import itertools

import pytest
from library_ioa.plugins.identity_service.app_generator import IdentityServiceAppGenerator
from mas.runtime.secrets import SecretRef
from mas.testkit.contracts.secret_generator import SecretGeneratorConformance
from mas.testkit.mocks.identity import bound_secrets

ORG = {"org_key": {"secret": "org-key"}}


class FakeService:
    apps: dict[str, str] = {}
    keys: list[str] = []
    counter = itertools.count(1)

    def __init__(self, api_key: str, python: str = "") -> None:
        assert api_key == "ORG-SECRET"
        FakeService.keys.append(api_key)

    def app_names(self) -> set[str]:
        return set(self.apps)

    def create_app(self, name: str, description: str) -> str:
        key = f"app-key-{name}-{next(self.counter)}"
        self.apps[name] = key
        return key


class Fake(IdentityServiceAppGenerator):
    client_factory = FakeService
    PARAMS_SCHEMA = {**IdentityServiceAppGenerator.PARAMS_SCHEMA, "examples": [ORG]}


@pytest.fixture(autouse=True)
def _fresh():
    FakeService.apps = {}
    FakeService.keys = []
    with bound_secrets({"org-key": "ORG-SECRET"}):
        yield


def test_it_creates_an_app_named_like_the_secret_and_returns_its_key() -> None:
    value = Fake().generate(SecretRef(name="app-key-worker-1"), {**ORG, "prefix": "app-key-"})
    assert list(FakeService.apps) == ["worker-1"]
    assert value.decode() == FakeService.apps["worker-1"]


def test_an_app_that_exists_is_not_reused() -> None:
    FakeService.apps["worker-1"] = "lost"
    with pytest.raises(RuntimeError, match="not kept here") as raised:
        Fake().generate(SecretRef(name="app-key-worker-1"), {**ORG, "prefix": "app-key-"})
    assert "ORG-SECRET" not in str(raised.value) and "lost" not in str(raised.value)


def test_a_name_the_service_would_refuse_is_refused_first() -> None:
    with pytest.raises(ValueError, match="valid Identity Service app name"):
        Fake().generate(SecretRef(name="x" * 70), ORG)
    assert FakeService.keys == []


def test_the_org_key_is_read_through_the_resolver_only() -> None:
    Fake().generate(SecretRef(name="a1"), ORG)
    assert FakeService.keys == ["ORG-SECRET"]


class ForgetfulService(FakeService):
    def app_names(self) -> set[str]:
        return set()


class FreshEachTime(Fake):
    client_factory = ForgetfulService


class TestGeneratorKit(SecretGeneratorConformance):
    """The kit calls ``generate`` again for the same name and wants a fresh value: this fake service forgets its apps.
    The refusal of an existing app is checked above."""

    plugin_class = FreshEachTime


# --- the client and its child-process worker, without an SDK or a network --------------------------------------------


def _run_client(monkeypatch: pytest.MonkeyPatch, op_result: str, code: int = 0):
    import subprocess
    from types import SimpleNamespace

    from library_ioa.plugins.identity_service import app_generator as mod

    seen: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        assert "ORG" in kw["input"] and kw["capture_output"] is True
        return SimpleNamespace(returncode=code, stdout=op_result)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return mod.IdentityServiceClient("ORG", "python-x"), seen


def test_the_client_runs_the_worker_in_isolated_mode_and_reads_its_json(monkeypatch: pytest.MonkeyPatch) -> None:
    client, seen = _run_client(monkeypatch, '["a", "b"]')
    assert client.app_names() == {"a", "b"}
    assert seen[0][:2] == ["python-x", "-I"] and seen[0][-1] == "app_names"
    client, seen = _run_client(monkeypatch, '"the-app-key"')
    assert client.create_app("n", "d") == "the-app-key" and seen[0][-1] == "create_app"


def test_a_failing_worker_is_one_value_free_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _run_client(monkeypatch, "secret-looking-output", code=1)
    with pytest.raises(RuntimeError, match="'app_names' failed") as raised:
        client.app_names()
    assert "secret-looking-output" not in str(raised.value)


def _run_worker(monkeypatch: pytest.MonkeyPatch, op: str, request: dict, apps: list[list[str]]) -> str:
    import io
    import json
    import sys
    from types import ModuleType, SimpleNamespace

    from library_ioa.plugins.identity_service import _sdk_worker as worker

    pages = iter(apps)

    class AppService:
        def ListApps(self, req):
            names = next(pages)
            more = bool(apps) and names is not apps[-1]
            return SimpleNamespace(
                apps=[SimpleNamespace(name=n) for n in names],
                pagination=SimpleNamespace(has_next_page=more, next_page="p2"),
            )

        def CreateApp(self, req):
            return SimpleNamespace(api_key="new-key")

    class Sdk:
        def __init__(self, api_key):
            assert api_key == "ORG"

        def get_app_service(self):
            return AppService()

    def module(name: str, **attrs):
        m = ModuleType(name)
        m.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, m)

    kw = lambda **k: SimpleNamespace(**k)  # noqa: E731
    module("identityservice")
    module("identityservice.sdk", IdentityServiceSdk=Sdk)
    for pkg in ("agntcy", "agntcy.identity", "agntcy.identity.service", "agntcy.identity.service.v1alpha1"):
        module(pkg)
    module("agntcy.identity.service.v1alpha1.app_service_pb2", ListAppsRequest=kw, CreateAppRequest=kw)
    module("agntcy.identity.service.v1alpha1.app_pb2", APP_TYPE_AGENT_A2A=1, App=kw)
    out = io.StringIO()
    monkeypatch.setattr(sys, "argv", ["_sdk_worker.py", op])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    monkeypatch.setattr(sys, "stdout", out)
    worker.main()
    return out.getvalue()


def test_the_worker_lists_every_page_and_creates_an_app(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = _run_worker(monkeypatch, "app_names", {"api_key": "ORG", "args": {}}, [["a"], ["b"]])
    assert listed == '["a", "b"]'
    created = _run_worker(monkeypatch, "create_app", {"api_key": "ORG", "args": {"name": "n", "description": ""}}, [])
    assert created == '"new-key"'


def test_the_worker_refuses_an_unknown_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit, match="unknown op 'nope'"):
        _run_worker(monkeypatch, "nope", {"api_key": "ORG", "args": {}}, [])
