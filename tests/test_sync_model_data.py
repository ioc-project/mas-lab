#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/sync_model_data.py (no network)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "sync_model_data.py"


def _load():
    spec = importlib.util.spec_from_file_location("sync_model_data", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


FACTS = {
    "providers": {
        "anthropic": {"mode": "explicit"},
        "openai": {"mode": "automatic"},
        "bedrock": {"mode": "explicit"},
    },
    "breakpoint_flags": ["supports_prompt_cache_breakpoint"],
}
LITELLM = {
    "sample_spec": {"litellm_provider": "x"},
    "claude-a": {
        "mode": "chat",
        "litellm_provider": "anthropic",
        "supports_prompt_caching": True,
        "cache_read_input_token_cost": 3e-07,
        "cache_creation_input_token_cost": 3.75e-06,
        "cache_creation_input_token_cost_above_1hr": 6e-06,
        "prompt_cache_min_tokens": 1024,
        "max_input_tokens": 200000,
    },
    "win-only": {"mode": "chat", "litellm_provider": "openai", "max_input_tokens": 8192},
    "gpt-b": {
        "mode": "chat",
        "litellm_provider": "openai",
        "supports_prompt_caching": True,
        "cache_read_input_token_cost": 1e-06,
    },
    "gpt-c": {
        "mode": "chat",
        "litellm_provider": "openai",
        "supports_prompt_cache_breakpoint": True,
        "supports_prompt_caching": True,
    },
    "text-embed": {"mode": "embedding", "litellm_provider": "openai", "supports_prompt_caching": True},
    "no-cache-info": {"mode": "chat", "litellm_provider": "openai"},
    "unmapped": {"mode": "chat", "litellm_provider": "reseller", "supports_prompt_caching": False},
}
MODELSDEV = {
    "anthropic": {
        "models": {
            "claude-a": {"cost": {"cache_read": 9, "cache_write": 9}},  # LiteLLM knows it: ignored
            "claude-new": {"cost": {"input": 1, "cache_read": 0.5, "cache_write": 6.25}},
            "claude-nocache": {"cost": {"input": 1}},
            "claude-window": {"cost": {"input": 1}, "limit": {"context": 123000}},
        }
    },
    "some-reseller": {"models": {"m": {"cost": {"cache_read": 1}}}},
}


def test_merge_takes_facts_over_litellm_over_models_dev() -> None:
    models = _load().merge(LITELLM, MODELSDEV, FACTS)
    assert models["claude-a"] == {
        "caching": True,
        "mode": "explicit",
        "min_tokens": 1024,
        "context_window": 200000,
        "price": {"read": 0.3, "write": 3.75, "write_1h": 6.0},
    }
    assert models["gpt-b"] == {"caching": True, "mode": "automatic", "price": {"read": 1.0}}
    assert models["gpt-c"]["mode"] == "explicit"  # a breakpoint flag beats the provider's mode
    assert models["unmapped"] == {"caching": False}  # a provider with no fact has no mode
    assert models["claude-new"] == {"caching": True, "mode": "explicit", "price": {"read": 0.5, "write": 6.25}}
    assert models["win-only"] == {"context_window": 8192, "mode": "automatic"}
    assert models["claude-window"] == {"context_window": 123000}
    assert not {"sample_spec", "text-embed", "no-cache-info", "claude-nocache", "m"} & set(models)
    assert list(models) == sorted(models)


def test_a_run_writes_the_file_once_and_check_follows_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    module = _load()
    lite, dev, out = tmp_path / "l.json", tmp_path / "d.json", tmp_path / "out.json"
    lite.write_text(json.dumps(LITELLM), encoding="utf-8")
    dev.write_text(json.dumps(MODELSDEV), encoding="utf-8")
    args = ["--from-litellm", str(lite), "--from-modelsdev", str(dev), "--output", str(out)]
    assert module.main(["--check", *args]) == 1  # no file yet
    assert module.main(args) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["kind"] == "LlmModelData" and "claude-a" in written["spec"]["models"]
    assert [source["id"] for source in written["spec"]["sources"]] == ["litellm", "models.dev", "facts"]
    assert module.main(["--check", *args]) == 0
    before = out.read_text(encoding="utf-8")
    assert module.main(args) == 0 and out.read_text(encoding="utf-8") == before  # same models keep the file
    lite.write_text(json.dumps({**LITELLM, "gpt-b": {**LITELLM["gpt-b"], "cache_read_input_token_cost": 2e-06}}))
    assert module.main(["--check", *args]) == 1
    capsys.readouterr()
