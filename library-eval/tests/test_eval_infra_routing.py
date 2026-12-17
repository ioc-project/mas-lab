#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Eval routes the judge model name through LLMProxy leaves."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from mas.library.eval.mce.runner import (
    _pipeline_for_routed_model,
    _resolve_infra_generation,
    _resolve_infra_proxy,
    install_openai_llm_service,
    resolve_infra,
)


def test_resolve_infra_routes_judge_model(monkeypatch) -> None:
    leaves = {
        "arm": {
            "api_base": "https://arm.example/v1",
            "api_key": {"secret": "arm"},
            "allowed": ["provider-a/model-a"],
        },
        "judge": {
            "api_base": "https://judge.example/v1",
            "api_key": {"secret": "judge"},
            "allowed": ["judge-model"],
            "default_model": "judge-model",
        },
    }
    proxy = {
        "api_base": "https://arm.example/v1",
        "api_key": {"secret": "arm"},
        "default_model": "provider-a/model-a",
    }
    monkeypatch.setattr(
        "mas.library.eval.mce.runner._resolve_infra_proxy",
        lambda: (proxy, SimpleNamespace(), leaves),
    )
    monkeypatch.setattr("mas.runtime.agent_defaults.resolve_default_model", lambda _ws: None)
    api_base, api_key, _model = resolve_infra(model="judge-model")
    assert api_base == "https://judge.example/v1"
    assert api_key == {"secret": "judge"}


def test_judge_scheduler_steps_come_from_that_leaf() -> None:
    leaves = {
        "arm": {
            "api_base": "https://arm.example/v1",
            "api_key": {"secret": "arm"},
            "allowed": ["provider-a/model-a"],
            "pipeline": [{"middleware": "llm_scheduler", "params": {"max_in_flight": 1}}],
        },
        "judge": {
            "api_base": "https://judge.example/v1",
            "api_key": {"secret": "judge"},
            "allowed": ["judge-model"],
            "pipeline": [{"middleware": "llm_scheduler", "params": {"max_in_flight": 7}}],
        },
    }
    proxy = {"api_base": "https://arm.example/v1", "pipeline": []}
    steps = _pipeline_for_routed_model("judge-model", proxy, leaves)
    assert steps[0]["params"]["max_in_flight"] == 7
    arm_steps = _pipeline_for_routed_model("provider-a/model-a", proxy, leaves)
    assert arm_steps[0]["params"]["max_in_flight"] == 1


def test_resolve_infra_fallback_when_proxy_missing(monkeypatch) -> None:
    monkeypatch.setattr(
        "mas.library.eval.mce.runner._resolve_infra_proxy",
        lambda: (None, None, {}),
    )
    # No key here: the judge key rule picks the default secret for the default endpoint only.
    assert resolve_infra() == ("", None, "gpt-4o")
    assert resolve_infra(model="judge-x") == ("", None, "judge-x")


def test_resolve_infra_canonicalizes_judge_alias(monkeypatch) -> None:
    leaves = {
        "arm": {
            "api_base": "https://arm.example/v1",
            "api_key": {"secret": "arm"},
            "allowed": ["provider-a/model-a"],
        },
        "judge": {
            "api_base": "https://judge.example/v1",
            "api_key": {"secret": "judge"},
            "allowed": ["judge-model"],
            "mappings": {"judge-alias": "judge-model"},
            "default_model": "judge-model",
        },
    }
    proxy = {
        "api_base": "https://arm.example/v1",
        "api_key": {"secret": "arm"},
        "default_model": "provider-a/model-a",
    }
    monkeypatch.setattr(
        "mas.library.eval.mce.runner._resolve_infra_proxy",
        lambda: (proxy, SimpleNamespace(), leaves),
    )
    monkeypatch.setattr("mas.runtime.agent_defaults.resolve_default_model", lambda _ws: None)
    api_base, api_key, resolved = resolve_infra(model="judge-alias")
    assert api_base == "https://judge.example/v1"
    assert api_key == {"secret": "judge"}
    assert resolved == "judge-model"


def test_resolve_infra_unclaimed_judge_is_error(monkeypatch) -> None:
    leaves = {
        "arm": {
            "api_base": "https://arm.example/v1",
            "api_key": {"secret": "arm"},
            "allowed": ["provider-a/model-a"],
        },
        "judge": {
            "api_base": "https://judge.example/v1",
            "api_key": {"secret": "judge"},
            "allowed": ["judge-model"],
        },
    }
    proxy = {
        "api_base": "https://arm.example/v1",
        "api_key": {"secret": "arm"},
        "default_model": "provider-a/model-a",
    }
    monkeypatch.setattr(
        "mas.library.eval.mce.runner._resolve_infra_proxy",
        lambda: (proxy, SimpleNamespace(), leaves),
    )
    with pytest.raises(KeyError, match="not claimed"):
        resolve_infra(model="unknown-judge")
    with pytest.raises(KeyError, match="not claimed"):
        _pipeline_for_routed_model("unknown-judge", proxy, leaves)


def test_resolve_infra_uses_leaf_default_when_model_omitted(monkeypatch) -> None:
    proxy = {
        "api_base": "https://arm.example/v1",
        "api_key": {"secret": "arm"},
        "default_model": "provider-a/model-a",
    }
    monkeypatch.setattr(
        "mas.library.eval.mce.runner._resolve_infra_proxy",
        lambda: (proxy, SimpleNamespace(), {}),
    )
    monkeypatch.setattr("mas.runtime.agent_defaults.resolve_default_model", lambda _ws: None)
    api_base, api_key, resolved = resolve_infra()
    assert api_base == "https://arm.example/v1"
    assert api_key == {"secret": "arm"}
    assert resolved == "provider-a/model-a"


def test_resolve_infra_generation_from_proxy(monkeypatch) -> None:
    proxy = {"generation": {"max_tokens": 32}}
    monkeypatch.setattr(
        "mas.library.eval.mce.runner._resolve_infra_proxy",
        lambda: (proxy, SimpleNamespace(), {}),
    )
    assert _resolve_infra_generation() == {"max_tokens": 32}


def test_resolve_infra_proxy_import_error(monkeypatch) -> None:
    import builtins

    real_import = builtins.__import__

    def blocked(name, globals=None, locals=None, fromlist=(), level=0):
        if name in {"mas.ctl.infra.resolve", "mas.lab.workspace"}:
            raise ImportError(name)
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", blocked)
    assert _resolve_infra_proxy() == (None, None, {})


def test_resolve_infra_proxy_missing_workspace(monkeypatch) -> None:
    class _WS:
        found = False

        @classmethod
        def load(cls):
            return cls()

    monkeypatch.setattr("mas.lab.workspace.WorkspaceConfig", _WS)
    proxy, ws, leaves = _resolve_infra_proxy()
    assert proxy is None
    assert ws.found is False
    assert leaves == {}


def test_resolve_infra_proxy_no_refs(monkeypatch) -> None:
    class _WS:
        found = True
        effective_infra_refs: list = []

        @classmethod
        def load(cls):
            return cls()

    monkeypatch.setattr("mas.lab.workspace.WorkspaceConfig", _WS)
    proxy, ws, leaves = _resolve_infra_proxy()
    assert proxy is None
    assert ws.found is True
    assert leaves == {}


def test_resolve_infra_proxy_resolve_failure_raises(monkeypatch) -> None:
    class _WS:
        found = True
        effective_infra_refs = ["infra:proxy"]

        @classmethod
        def load(cls):
            return cls()

    def _boom(*_args, **_kwargs):
        raise RuntimeError("no infra")

    monkeypatch.setattr("mas.lab.workspace.WorkspaceConfig", _WS)
    monkeypatch.setattr("mas.ctl.infra.resolve.resolve_infra_refs", _boom)
    with pytest.raises(RuntimeError, match="no infra"):
        _resolve_infra_proxy()


def test_resolve_infra_proxy_returns_leaves(monkeypatch) -> None:
    class _WS:
        found = True
        effective_infra_refs = ["infra:proxy"]

        @classmethod
        def load(cls):
            return cls()

    resolved = SimpleNamespace(
        llm_proxy={"api_base": "https://arm.example/v1"},
        llm_proxies={"arm": {"api_base": "https://arm.example/v1"}},
    )
    monkeypatch.setattr("mas.lab.workspace.WorkspaceConfig", _WS)
    monkeypatch.setattr("mas.ctl.infra.resolve.resolve_infra_refs", lambda *_a, **_k: resolved)
    proxy, _ws, leaves = _resolve_infra_proxy()
    assert proxy == {"api_base": "https://arm.example/v1"}
    assert leaves == {"arm": {"api_base": "https://arm.example/v1"}}


def test_install_openai_llm_service_routes_and_is_idempotent(monkeypatch) -> None:
    import mas.library.eval.mce.runner as runner

    monkeypatch.setattr(runner, "_service", None)
    monkeypatch.setattr(runner, "_jury", None)

    proxy = {
        "api_base": "https://judge.example/v1",
        "pipeline": [{"middleware": "llm_scheduler", "params": {"max_in_flight": 7}}],
    }
    leaves = {"judge": dict(proxy, allowed=["judge-model"])}
    installed: list = []  # the judge must never install a process-wide policy: the agents run under it

    monkeypatch.setattr(
        runner,
        "resolve_infra",
        lambda model=None: ("https://judge.example/v1", {"secret": "judge"}, model or "judge-model"),
    )
    monkeypatch.setattr(runner, "_resolve_infra_proxy", lambda: (proxy, SimpleNamespace(), leaves))
    monkeypatch.setattr(runner, "_resolve_infra_generation", lambda: {})
    monkeypatch.setattr(runner, "_make_deepeval_model", lambda **_k: None)

    class _Client:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    monkeypatch.setattr("openai.OpenAI", _Client)
    monkeypatch.setattr(
        "mas.library.standard.lib.llm_scheduler.install_policy_from_pipeline",
        lambda steps: installed.append(list(steps)),
    )

    class _Jury:
        def __init__(self, _cfg):
            pass

    class _LLMClient:
        query = None

    monkeypatch.setattr("metrics_computation_engine.llm_judge.jury.Jury", _Jury)
    monkeypatch.setattr("metrics_computation_engine.llm_judge.llm.LLMClient", _LLMClient)

    from secret_fakes import bound_secrets

    with bound_secrets({"judge": "test-key"}):
        first = install_openai_llm_service(model_override="judge-model")
        assert first == "judge-model"
        assert installed == []
        policy = runner._service.policy
        assert policy.max_in_flight == 7
        assert policy.user == "pipeline" and "user" in policy.keys

        second = install_openai_llm_service(model_override="judge-model")
        assert second == "judge-model"
        assert installed == []
        cfg = runner.llm_service_config()
        assert "api_key" not in cfg
        assert cfg["model"] == "judge-model"
        assert "test-key" not in json.dumps(cfg)


@pytest.mark.no_secrets
def test_install_openai_llm_service_missing_secret_raises(monkeypatch) -> None:
    import mas.library.eval.mce.runner as runner
    from mas.runtime.secrets.errors import SecretMissing

    monkeypatch.setattr(runner, "_service", None)
    monkeypatch.setattr(runner, "_jury", None)
    monkeypatch.setattr(
        runner,
        "resolve_infra",
        lambda model=None: ("https://judge.example/v1", {"secret": "judge"}, "judge-model"),
    )
    monkeypatch.setattr(runner, "_resolve_infra_proxy", lambda: (None, None, {}))
    with pytest.raises(SecretMissing, match="judge"):
        install_openai_llm_service(model_override="judge-model")


def test_a_judge_without_a_scheduler_policy_is_not_limited_and_never_takes_the_agents(monkeypatch, tmp_path) -> None:
    """No policy on the judge's infra: its calls are free, and the agents' installed policy is untouched."""
    import mas.library.eval.mce.runner as runner
    from mas.library.standard.lib import llm_scheduler as sched

    agents = sched.SchedulerPolicy(max_in_flight=1, state_path=tmp_path / "s.json")
    sched.install_policy(agents)
    try:
        monkeypatch.setattr(runner, "_resolve_infra_proxy", lambda **_k: ({"api_base": "x"}, None, {}))
        policy = runner._judge_policy("judge-model", {})
        assert not policy.enabled()
        assert sched.current_policy() is agents
    finally:
        sched.reset_policy()


def test_a_judge_call_does_not_wait_for_an_agent_slot(monkeypatch, tmp_path) -> None:
    """The agents hold their one slot; a judge call under its own bucket still goes through."""
    import mas.library.eval.mce.runner as runner
    from mas.library.standard.lib import llm_scheduler as sched

    state = tmp_path / "s.json"
    agents = sched.SchedulerPolicy(max_in_flight=1, state_path=state)
    judge = agents.for_owner(runner.JUDGE_OWNER)
    assert agents.bucket_key(model="m") != judge.bucket_key(model="m")
    sched.install_policy(agents)
    held = sched.acquire(model="m")
    try:
        monkeypatch.setattr(
            runner, "_service", runner._JudgeService(model="m", base_url="", api_key=None, policy=judge)
        )
        before = runner.judge_calls()
        assert runner.paced_live_call(lambda: "answered", model="m") == "answered"
        assert runner.calls_since(before) == {"m": 1}
    finally:
        sched.release(held)
        sched.reset_policy()


def test_a_step_names_its_own_infra_apart_from_the_workspace(tmp_path) -> None:
    """``infra_refs`` of a step resolve relative to the experiment, and give the judge's endpoint and model."""
    infra = (
        "apiVersion: infra/v1\nkind: LLMProxy\nmetadata: {name: judge}\n"
        "spec:\n  protocol: openai\n  proxy: {api_base: 'http://127.0.0.1:1/v1', api_key: {secret: judge}}\n"
        "  models:\n    mappings: {default: judge-model}\n    allowed: [judge-model]\n"
        "    defaults: {llm: default}\n"
    )
    (tmp_path / "judge.yaml").write_text(infra, encoding="utf-8")
    api_base, api_key, model = resolve_infra(model="judge-model", infra_refs=["judge.yaml"], anchor=tmp_path)
    assert api_base == "http://127.0.0.1:1/v1"
    assert model == "judge-model"
    assert str(api_key).startswith("secret:judge")


def test_judge_infra_reads_the_step_config_relative_to_its_pipeline_file(tmp_path) -> None:
    from types import SimpleNamespace

    from mas.library.lab.steps.eval.judge_infra import judge_infra

    ctx = SimpleNamespace(pipeline=SimpleNamespace(config_path=tmp_path / "experiment.yaml"))
    assert judge_infra({}, ctx) == {}
    assert judge_infra({"infra_refs": ["a.yaml", " "]}, ctx) == {"infra_refs": ["a.yaml"], "anchor": tmp_path}
