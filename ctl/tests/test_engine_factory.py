#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Engine selection — live or llm_cache replay; no silent SimulatedEngine fallback."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.manifest.sampling import resolve_sampling_param
from mas.ctl.session.engine_factory import (
    _cache_read_enabled,
    _stream_enabled,
    _strict_replay,
    build_engine,
    resolve_model_name,
)
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.runtime.secrets import SecretMissing

_CI_REPLAY = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "llm-cache" / "ci-replay.yaml"


def test_build_engine_errors_without_infra(monkeypatch, tmp_path):
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    ctx = AutoCtxAssembler()
    manifest = {"spec": {"models": [{"model": "gpt-4o"}]}}

    with pytest.raises(RuntimeError, match="OPENAI_BASE_URL"):
        build_engine(
            ctx,
            manifest,
            ResolvedInfra(refs=[], llm_proxy={}),
            anchor=tmp_path,
        )


def test_build_engine_uses_openai_base_url_when_infra_has_no_api_base(monkeypatch, tmp_path):
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    sel = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        ResolvedInfra(refs=[], llm_proxy={"api_key": {"secret": "openai"}}),
        anchor=tmp_path,
    )
    assert sel.mode == "live"
    assert sel.engine.api_base == "http://127.0.0.1:11434/v1"
    # The provider that makes the calls is built from the infra dicts, so it has to use it too.
    assert sel.engine.llm_provider.api_base == "http://127.0.0.1:11434/v1"


def test_the_default_secret_is_not_sent_to_the_host_openai_base_url_names(monkeypatch, tmp_path):
    # kills: the openai default secret applied to any host the environment or a leaf names
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://gw.example/v1")
    with pytest.raises(RuntimeError, match="no api_key SecretRef"):
        build_engine(
            AutoCtxAssembler(),
            {"spec": {"models": [{"model": "gpt-4o"}]}},
            ResolvedInfra(refs=[], llm_proxy={}),
            anchor=tmp_path,
        )


@pytest.mark.no_secrets
def test_build_engine_live_requires_api_key(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ctx = AutoCtxAssembler()
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)

    with pytest.raises(SecretMissing, match="openai/value"):
        build_engine(ctx, {"spec": {"models": [{"model": "gpt-4o"}]}}, infra, anchor=tmp_path)


def test_build_engine_cache_read_only_needs_no_api_key(monkeypatch, tmp_path):
    """Exclusive replay answers from the cache only, so it asks for no key."""
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from mas.runtime.layers.pipeline import is_cache_middleware

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)

    sel = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
        cache_read_only=True,
    )
    steps = [s for s in (sel.engine.llm_proxy or {}).get("pipeline") or [] if is_cache_middleware(s)]
    assert sel.mode == "replay"
    assert steps
    assert steps[0]["params"]["raise_on_miss"] is True
    assert steps[0]["params"]["allow_write"] is False
    assert sel.engine._infra_stack is not None


def test_build_engine_cache_read_flag_inserts_llm_cache_step(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from mas.runtime.layers.pipeline import is_cache_middleware

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)

    sel = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
        cache_read_override=True,
        cache_write_override=False,
    )
    steps = [s for s in (sel.engine.llm_proxy or {}).get("pipeline") or [] if is_cache_middleware(s)]
    assert steps
    assert steps[0]["params"]["allow_read"] is True
    assert steps[0]["params"]["allow_write"] is False
    assert sel.engine._infra_stack is not None


def test_build_engine_uses_the_agent_llm_stack(monkeypatch, tmp_path):
    from mas.ctl.infra.bind import bind_flavour
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    desk_cache = tmp_path / "desk.json"
    other_cache = tmp_path / "other.json"
    infra = bind_flavour(
        ResolvedInfra(
            llm_proxy={"api_base": "http://127.0.0.1:9/v1", "api_key": {"secret": "openai"}, "pipeline": []},
            stacks={
                "desk-llm": [{"layer": "llm_cache", "for": ["llm"], "params": {"cache_path": str(desk_cache)}}],
                "other-llm": [{"layer": "llm_cache", "for": ["llm"], "params": {"cache_path": str(other_cache)}}],
            },
        ),
        {
            "bind": {
                "llm": {"stack": "other-llm"},
                "agents": {"desk": {"llm": {"stack": "desk-llm"}}},
            }
        },
        agent_ids=["desk", "other"],
    )
    desk = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
        cache_read_only=True,
        agent_id="desk",
    )
    other = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
        cache_read_only=True,
        agent_id="other",
    )
    desk_steps = list((desk.engine.llm_proxy or {}).get("pipeline") or [])
    other_steps = list((other.engine.llm_proxy or {}).get("pipeline") or [])
    assert any((step.get("params") or {}).get("cache_path") == str(desk_cache) for step in desk_steps)
    assert any((step.get("params") or {}).get("cache_path") == str(other_cache) for step in other_steps)


@pytest.mark.no_secrets
def test_build_engine_live_with_cache_still_requires_api_key(monkeypatch, tmp_path):
    """A readable cache does not excuse a missing key: a miss would fail mid-run."""
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    cache = tmp_path / "mas" / "llm_cache.json"
    cache.parent.mkdir(parents=True)
    cache.write_text('{"some-key": {"content": "Paris", "usage": {}, "source": "cache"}}', encoding="utf-8")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)

    with pytest.raises(SecretMissing, match="openai/value"):
        build_engine(AutoCtxAssembler(), {"spec": {"models": [{"model": "gpt-4o"}]}}, infra, anchor=tmp_path)


def test_build_engine_rejects_a_string_api_key(tmp_path):
    """A plaintext string is not a SecretRef."""
    from mas.ctl.infra.models import InfraManifest
    from mas.runtime.secrets.errors import SecretRefError

    path = tmp_path / "proxy.yaml"
    path.write_text(
        "apiVersion: infra/v1\nkind: LLMProxy\nmetadata: {name: arm}\n"
        "spec:\n  protocol: openai\n  proxy:\n    api_base: https://h.example/v1\n"
        "    api_key: not-a-ref\n",
        encoding="utf-8",
    )
    with pytest.raises(SecretRefError, match="SecretRef"):
        InfraManifest.load(path)


def test_build_engine_replay_does_not_require_api_key(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from mas.library.standard.plugins.engine.live import LiveLlmEngine
    from mas.library.standard.plugins.llm.openai import OpenAILLMProvider

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ctx = AutoCtxAssembler()
    infra = resolve_infra_refs([str(_CI_REPLAY)], anchor=tmp_path)
    assert _strict_replay(infra.llm_proxy) is True

    sel = build_engine(
        ctx,
        {"spec": {"models": [{"id": "main", "model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
    )
    assert sel.mode == "replay"
    assert isinstance(sel.engine, LiveLlmEngine)
    leaf = sel.engine
    assert leaf is sel.engine
    provider = leaf.llm_provider
    inner = getattr(provider, "inner", provider)
    assert isinstance(inner, OpenAILLMProvider) or isinstance(provider, OpenAILLMProvider)


def test_resolve_sampling_param_prefers_spec_models():
    manifest = {
        "spec": {
            "models": [{"model": "gpt-4", "temperature": 0.1, "max_tokens": 8000}],
            "llm": {"temperature": 0.9, "max_tokens": 500},
        }
    }
    assert resolve_sampling_param(manifest, "temperature", 0.7) == 0.1
    assert resolve_sampling_param(manifest, "max_tokens", 2000) == 8000


def test_resolve_sampling_param_matches_named_model_row():
    manifest = {
        "spec": {
            "models": [
                {"id": "main", "model": "gpt-4o", "temperature": 0.1},
                {"id": "alt", "model": "gpt-5-mini", "temperature": 0.9, "max_tokens": 111},
            ]
        }
    }
    assert resolve_sampling_param(manifest, "temperature", 0.7, model="gpt-5-mini") == 0.9
    assert resolve_sampling_param(manifest, "max_tokens", 2000, model="alt") == 111


def test_resolve_model_name_prefers_spec_models(monkeypatch):
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    manifest = {
        "spec": {
            "models": [{"model": "vertex_ai/gemini-2.5-pro"}],
            "llm": {"model": "gpt-4o"},
        }
    }
    assert resolve_model_name(manifest, None) == "vertex_ai/gemini-2.5-pro"


def test_resolve_model_name_any_uses_workspace_then_fails(monkeypatch):
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    manifest = {"spec": {"models": [{"model": "any"}]}}
    assert resolve_model_name(manifest, None, workspace_default="gpt-local") == "gpt-local"
    import pytest
    from mas.ctl.session.engine_factory import UnresolvedModelError

    with pytest.raises(UnresolvedModelError, match="will not substitute gpt-4o-mini"):
        resolve_model_name(manifest, None)


def test_build_engine_scripted_response_does_not_require_model(monkeypatch, tmp_path):
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from mas.runtime.driver.simulated import SimulatedEngine

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    ctx = AutoCtxAssembler()
    manifest = {
        "spec": {
            "models": [],
            "design_pattern": {"type": "scripted_response", "params": {"default": {"text": "ok"}}},
        }
    }
    sel = build_engine(
        ctx,
        manifest,
        ResolvedInfra(refs=[], llm_proxy={}),
        pattern_plugin_id="react@v1",
        anchor=tmp_path,
    )
    assert sel.mode == "scripted"
    assert isinstance(sel.engine, SimulatedEngine)


def test_resolve_model_name_parent_mas_default(monkeypatch):
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    manifest = {"spec": {"models": [{"model": "any"}]}}
    assert resolve_model_name(manifest, None, parent_default="gpt-4o", workspace_default="gpt-local") == "gpt-4o"


def test_resolve_model_name_experiment_default(monkeypatch):
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    manifest = {"spec": {"models": [{"model": "any"}]}}
    assert (
        resolve_model_name(
            manifest,
            None,
            parent_default="any",
            experiment_default="gpt-4o",
            workspace_default="gpt-local",
        )
        == "gpt-4o"
    )


def test_resolve_model_name_cli_override_beats_spec(monkeypatch):
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    manifest = {"spec": {"models": [{"model": "gpt-4o"}]}}
    assert resolve_model_name(manifest, None, forced="gpt-4.1") == "gpt-4.1"


def test_resolve_model_name_env_override_beats_spec(monkeypatch):
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    monkeypatch.setenv("MAS_CTL_MODEL", "bedrock/claude-haiku")
    manifest = {"spec": {"models": [{"model": "gpt-4o"}]}}
    assert resolve_model_name(manifest, None) == "bedrock/claude-haiku"


def test_resolve_model_name_unclaimed_with_several_leaves_is_error(monkeypatch):
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = ResolvedInfra(
        refs=[],
        llm_proxy={"api_base": "https://arm.example/v1", "api_key": {"secret": "arm"}, "allowed": ["m-a"]},
        llm_proxies={
            "arm": {"api_base": "https://arm.example/v1", "api_key": {"secret": "arm"}, "allowed": ["m-a"]},
            "judge": {"api_base": "https://judge.example/v1", "api_key": {"secret": "judge"}, "allowed": ["m-b"]},
        },
    )
    with pytest.raises(KeyError, match="not claimed"):
        resolve_model_name({"spec": {"models": [{"model": "gpt-4o"}]}}, infra)


@pytest.mark.no_secrets
def test_build_engine_ollama_needs_no_openai_key(monkeypatch, tmp_path):
    """standard:ollama starts with an empty secret store and no OPENAI_API_KEY (#190)."""
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from secret_fakes import bound_secrets

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = resolve_infra_refs(["standard:ollama"], anchor=tmp_path)
    with bound_secrets({}):
        sel = build_engine(
            AutoCtxAssembler(),
            {"spec": {"models": [{"model": "llama3.2"}]}},
            infra,
            anchor=tmp_path,
        )
    assert sel.mode == "live"
    assert sel.engine.model == "llama3.2"
    assert "11434" in str(sel.engine.api_base)


@pytest.mark.no_secrets
def test_build_engine_ollama_any_uses_infra_default_llm(monkeypatch, tmp_path):
    """model: any on standard:ollama is llama3.2 from infra defaults.llm (#191)."""
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from secret_fakes import bound_secrets

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = resolve_infra_refs(["standard:ollama"], anchor=tmp_path)
    with bound_secrets({}):
        sel = build_engine(
            AutoCtxAssembler(),
            {"spec": {"models": [{"model": "any"}]}},
            infra,
            anchor=tmp_path,
        )
    assert sel.engine.model == "llama3.2"


def test_resolve_model_name_any_uses_infra_default_llm(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs

    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = resolve_infra_refs(["standard:ollama"], anchor=tmp_path)
    assert resolve_model_name({"spec": {"models": [{"model": "any"}]}}, infra) == "llama3.2"


def test_trip_planner_moderator_on_ollama_is_llama32(monkeypatch, tmp_path):
    import yaml
    from mas.ctl.infra.resolve import resolve_infra_refs

    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    path = Path(__file__).resolve().parents[2] / "library-samples/apps/trip-planner/agents/moderator.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    infra = resolve_infra_refs(["standard:ollama"], anchor=tmp_path)
    assert resolve_model_name(doc, infra) == "llama3.2"


def test_resolve_model_name_infra_default_beats_workspace(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs

    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = resolve_infra_refs(["standard:ollama"], anchor=tmp_path)
    assert (
        resolve_model_name(
            {"spec": {"models": [{"model": "any"}]}},
            infra,
            workspace_default="gpt-local",
        )
        == "llama3.2"
    )


def test_resolve_model_name_experiment_beats_infra_default(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs

    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = resolve_infra_refs(["standard:ollama"], anchor=tmp_path)
    assert (
        resolve_model_name(
            {"spec": {"models": [{"model": "any"}]}},
            infra,
            experiment_default="mistral",
            workspace_default="gpt-local",
        )
        == "mistral"
    )


def test_resolve_model_name_any_uses_overridden_infra_default_llm(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs

    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = resolve_infra_refs(
        ["standard:ollama"],
        anchor=tmp_path,
        overrides=('.infra.spec.models.defaults.llm="qwen2.5:7b-instruct"',),
    )
    assert resolve_model_name({"spec": {"models": [{"model": "any"}]}}, infra) == "qwen2.5:7b-instruct"


def test_resolve_model_name_any_uses_mappings_default_when_no_infra_llm(monkeypatch):
    monkeypatch.delenv("MAS_CTL_MODEL", raising=False)
    monkeypatch.delenv("MAS_LLM_MODEL", raising=False)
    infra = ResolvedInfra(
        refs=[],
        llm_proxy={
            "api_base": "https://api.openai.com/v1",
            "mappings": {"default": "gpt-4o-mini"},
        },
    )
    assert resolve_model_name({"spec": {"models": [{"model": "any"}]}}, infra) == "gpt-4o-mini"


def test_resolve_sampling_param_falls_back_to_deprecated_spec_llm(caplog):
    manifest = {"spec": {"llm": {"temperature": 0.2, "max_tokens": 4096}}}
    with caplog.at_level(logging.WARNING):
        assert resolve_sampling_param(manifest, "temperature", 0.7) == 0.2
        assert resolve_sampling_param(manifest, "max_tokens", 2000) == 4096
    assert "spec.llm is deprecated" in caplog.text


def test_build_engine_loads_nested_reasoning_from_spec_models(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    ctx = AutoCtxAssembler()
    manifest = {
        "spec": {
            "models": [
                {
                    "model": "gpt-5",
                    "reasoning": {"effort": "low", "budget_tokens": 64, "exclude": True},
                }
            ]
        }
    }
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)
    sel = build_engine(ctx, manifest, infra, anchor=tmp_path)
    leaf = sel.engine
    assert leaf.reasoning.effort == "low"
    assert leaf.reasoning.budget_tokens == 64
    assert leaf.reasoning.exclude is True
    assert leaf.reasoning.exclude_from_spec is True


def test_build_engine_output_limits_from_infra_generation(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("MAS_LLM_MAX_TOKENS", raising=False)
    limits_ref = tmp_path / "limits.yaml"
    limits_ref.write_text(
        "apiVersion: infra/v1\nkind: LLMProxy\nmetadata: {name: limits}\n"
        "spec:\n  models:\n    generation:\n      max_tokens: 4096\n"
        "      max_output_tokens: 8000\n      on_truncation: escalate\n",
        encoding="utf-8",
    )
    infra = resolve_infra_refs(["standard:openai", str(limits_ref)], anchor=tmp_path)
    assert infra.llm_proxy["generation"]["max_output_tokens"] == 8000
    ctx = AutoCtxAssembler()
    manifest = {"spec": {"models": [{"model": "onprem/qwen3"}]}}

    leaf = build_engine(ctx, manifest, infra, anchor=tmp_path).engine
    assert leaf.output_limits.max_tokens == 4096
    assert leaf.output_limits.truncation.action == "escalate"

    capped = {"spec": {"models": [{"model": "onprem/qwen3", "max_tokens": 20000}]}}
    leaf = build_engine(ctx, capped, infra, anchor=tmp_path).engine
    assert leaf.output_limits.max_tokens == 8000

    bare = resolve_infra_refs(["standard:openai"], anchor=tmp_path)
    leaf = build_engine(ctx, manifest, bare, anchor=tmp_path).engine
    assert leaf.output_limits.budget is None


def test_cache_and_stream_from_runtime_engine():
    rt = {"cache": {"read": False}, "stream": True}
    assert _cache_read_enabled(rt) is False
    assert _stream_enabled(rt) is True


def test_build_engine_installs_infra_pipeline(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from mas.library.standard.plugins.engine.live import LiveLlmEngine

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)
    infra.llm_proxy["pipeline"] = [
        {"layer": "llm_cache", "params": {"allow_read": False, "allow_write": False}},
    ]
    sel = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
    )
    assert type(sel.engine) is LiveLlmEngine
    assert sel.engine._infra_stack is not None


async def test_build_engine_installs_tool_destinations(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from mas.library.standard.plugins.engine.live import LiveLlmEngine
    from mas.runtime.schema.egress import InvokeEngineIo

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)
    infra.tool_server_registry = {
        "local": {
            "id": "local",
            "protocol": "local",
            "tools": ["alpha"],
            "pipeline": [
                {
                    "layer": "fault_inject",
                    "for": ["tool"],
                    "per": "destination",
                    "params": {"rate": 1.0, "message": "dest fault"},
                }
            ],
        }
    }
    sel = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
    )
    assert type(sel.engine) is LiveLlmEngine
    assert sel.engine._tool_destinations
    sel.engine.set_scheduled_tool("alpha", {})
    hit = await sel.engine.ainvoke(InvokeEngineIo(correlation_id=1, op="TOOL_CALL"))
    assert hit.response_kind == "ERROR"
    assert "dest fault" in (hit.text or "")
    sel.engine.set_scheduled_tool("beta", {})
    miss = await sel.engine.ainvoke(InvokeEngineIo(correlation_id=2, op="TOOL_CALL"))
    assert "dest fault" not in (miss.text or "")


async def test_build_engine_installs_tool_pipeline(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig
    from mas.library.standard.plugins.engine.live import LiveLlmEngine
    from mas.runtime.schema.egress import InvokeEngineIo

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)
    infra.tool_pipeline = [
        {
            "layer": "fault_inject",
            "for": ["tool"],
            "per": "all",
            "params": {"rate": 1.0, "message": "injected fault"},
        }
    ]
    sel = build_engine(
        AutoCtxAssembler(),
        {"spec": {"models": [{"model": "gpt-4o"}]}},
        infra,
        anchor=tmp_path,
    )
    assert type(sel.engine) is LiveLlmEngine
    assert sel.engine._tool_stack is not None
    ret = await sel.engine.ainvoke(InvokeEngineIo(correlation_id=1, op="TOOL_CALL"))
    assert ret.response_kind == "ERROR"
    assert "injected fault" in (ret.text or "")


def test_strict_replay_false_when_registry_empty(monkeypatch):
    class _Empty:
        def entries_named(self, *args, **kwargs):
            del args, kwargs
            return []

        def resolve_by_type(self, *args, **kwargs):
            del args, kwargs
            return None

    monkeypatch.setattr("mas.runtime.registry.get_registry", lambda: _Empty())
    assert (
        _strict_replay(
            {
                "pipeline": [
                    {"layer": "llm_cache", "params": {"raise_on_miss": True}},
                ]
            }
        )
        is False
    )


def _llm_proxy_file(tmp_path, api_base: str) -> str:
    path = tmp_path / "llm.yaml"
    path.write_text(
        "apiVersion: infra/v1\nkind: LLMProxy\nmetadata:\n  name: llm\n"
        f"spec:\n  protocol: openai\n  proxy:\n    api_base: {api_base}\n    api_key: {{secret: openai}}\n"
        "  models:\n    mappings:\n      default: gpt-4o\n",
        encoding="utf-8",
    )
    return str(path)


def _build_from(monkeypatch, tmp_path, ref: str):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    infra = resolve_infra_refs([ref], anchor=tmp_path)
    return build_engine(AutoCtxAssembler(), {"spec": {"models": [{"model": "gpt-4o"}]}}, infra, anchor=tmp_path)


def test_build_engine_warns_when_openai_base_url_is_ignored(monkeypatch, tmp_path, caplog):
    """A file that hardcodes the address wins over OPENAI_BASE_URL, and says so."""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    with caplog.at_level("WARNING"):
        sel = _build_from(monkeypatch, tmp_path, _llm_proxy_file(tmp_path, "https://example.invalid/v1"))
    assert any("OPENAI_BASE_URL" in r.getMessage() and "ignored" in r.getMessage() for r in caplog.records)
    assert sel.engine.llm_provider.api_base == "https://example.invalid/v1"


def test_a_file_with_a_key_and_no_api_base_follows_openai_base_url(monkeypatch, tmp_path):
    """The documented fallback: the file keeps its key, the address comes from the environment."""
    path = tmp_path / "llm.yaml"
    path.write_text(
        "apiVersion: infra/v1\nkind: LLMProxy\nmetadata:\n  name: llm\n"
        "spec:\n  protocol: openai\n  proxy:\n    api_key: {secret: openai}\n"
        "  models:\n    mappings:\n      default: gpt-4o\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    sel = _build_from(monkeypatch, tmp_path, str(path))
    assert sel.engine.api_base == "https://example.invalid/v1"
    assert sel.engine.llm_provider.api_base == "https://example.invalid/v1"


def test_standard_openai_uses_the_url_in_the_file(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    with caplog.at_level("WARNING"):
        sel = _build_from(monkeypatch, tmp_path, "standard:openai")
    assert sel.engine.llm_provider.api_base == "https://api.openai.com/v1"
    assert any("OPENAI_BASE_URL" in r.getMessage() and "ignored" in r.getMessage() for r in caplog.records)


def test_standard_openai_uses_openai_when_the_env_var_is_unset(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    sel = _build_from(monkeypatch, tmp_path, "standard:openai")
    assert sel.engine.llm_provider.api_base == "https://api.openai.com/v1"


def test_standard_openai_does_not_follow_openai_api_base(monkeypatch, tmp_path):
    """The file names OPENAI_BASE_URL. The older OPENAI_API_BASE name is not read."""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_BASE", "http://127.0.0.1:9/v1")
    sel = _build_from(monkeypatch, tmp_path, "standard:openai")
    assert sel.engine.llm_provider.api_base == "https://api.openai.com/v1"


def test_a_plain_api_base_in_the_file_is_not_stolen_by_openai_base_url(monkeypatch, tmp_path):
    """A custom URL in the file wins over a leftover OPENAI_BASE_URL."""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    ref = _llm_proxy_file(tmp_path, "http://127.0.0.1:11434/v1")
    sel = _build_from(monkeypatch, tmp_path, ref)
    assert sel.engine.llm_provider.api_base == "http://127.0.0.1:11434/v1"


def test_runtime_engine_cache_kill_switch_turns_off_an_infra_llm_cache_step():
    from mas.ctl.session.engine_factory import _ensure_llm_cache_pipeline

    proxy = {"pipeline": [{"layer": "llm_cache", "params": {"allow_read": True, "allow_write": True}}]}
    _ensure_llm_cache_pipeline(
        proxy,
        cache_read=False,
        cache_write=False,
        cache_read_only=False,
        cache_path=None,
        cache_read_override=None,
        cache_write_override=None,
        cache_disabled=True,
    )
    params = proxy["pipeline"][0]["params"]
    assert params["allow_read"] is False and params["allow_write"] is False


def test_no_cache_step_is_inserted_by_default():
    from mas.ctl.session.engine_factory import _ensure_llm_cache_pipeline

    proxy: dict = {"api_base": "http://x/v1"}
    _ensure_llm_cache_pipeline(
        proxy,
        cache_read=False,
        cache_write=False,
        cache_read_only=False,
        cache_path=None,
        cache_read_override=None,
        cache_write_override=None,
    )
    assert not proxy.get("pipeline")


@pytest.mark.no_secrets
def test_build_engine_refuses_a_default_endpoint_leaf_without_its_secret(monkeypatch, tmp_path):
    """A leaf with no api_base goes to the provider's default endpoint and still needs its key."""
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    infra = ResolvedInfra(
        refs=[],
        llm_proxy={"api_base": "http://127.0.0.1:9/v1", "api_key": {"secret": "openai"}},
        llm_proxies={
            "local": {"api_base": "http://127.0.0.1:9/v1", "api_key": {"secret": "openai"}},
            "upstream": {"protocol": "openai", "api_key": {"secret": {"name": "upstream", "key": "token"}}},
        },
    )
    from secret_fakes import bound_secrets

    with bound_secrets({"openai": "k"}), pytest.raises(SecretMissing, match="upstream/token") as caught:
        build_engine(AutoCtxAssembler(), {"spec": {"models": [{"model": "gpt-4o"}]}}, infra, anchor=tmp_path)
    assert caught.value.ref.name == "upstream"


def test_the_engines_come_from_the_registry_not_from_a_class_named_in_the_factory() -> None:
    import ast
    import inspect

    from mas.ctl.session import engine_factory
    from mas.library.standard.plugins.engine.live import LiveLlmEngine
    from mas.runtime.contracts.engine import NoEngine, new_engine
    from mas.runtime.driver.simulated import SimulatedEngine

    assert isinstance(new_engine("simulated"), SimulatedEngine)
    from mas.runtime.registry import get_registry

    assert get_registry().default_for("engine") == "live"
    assert get_registry().resolve_by_type("engine", "live").load_class() is LiveLlmEngine
    with pytest.raises(NoEngine):
        new_engine("no-such-engine")
    imported = {
        alias.name
        for node in ast.walk(ast.parse(inspect.getsource(engine_factory)))
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert not imported & {"LiveLlmEngine", "SimulatedEngine"}
