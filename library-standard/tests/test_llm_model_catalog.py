#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Versioned LLM model capability catalog."""

from __future__ import annotations

from mas.library.standard.lib.llm.catalog import load_model_catalog
from mas.runtime.contracts.model_catalog import accepts_modality, current_catalog


def test_catalog_loads_curated_models_and_sources():
    catalog = current_catalog()
    assert catalog.version
    assert any(s.get("id") == "litellm" for s in catalog.sources)
    gpt5 = catalog.info("openai/gpt-5")
    assert gpt5 is not None
    assert gpt5.context_window == 400000
    assert gpt5.supports("reasoning.effort") is True
    assert gpt5.supports("think") is False
    gemma = catalog.info("gemma-4-26b")
    assert gemma is not None
    assert gemma.supports("think") is True
    assert catalog.info("no-such-model") is None
    assert any(s.get("id") == "models-dev" for s in catalog.sources)
    assert any(s.get("id") == "openclaw" for s in catalog.sources)
    gemini = catalog.info("gemini-2.5-pro")
    assert gemini is not None
    assert gemini.clamp("reasoning.budget_tokens", 99_999) == 32768
    flash = catalog.info("gemini-2.5-flash")
    assert flash is not None
    assert flash.supports("think") is False
    assert flash.supports("reasoning.mode") is False
    assert flash.pricing["input_per_million_tokens"] == 0.30
    assert flash.pricing["cached_input_per_million_tokens"] == 0.03
    assert flash.pricing["output_per_million_tokens"] == 2.50
    assert catalog.info("default") is None
    toy_unlisted = catalog.info("gpt-5-mini")
    assert toy_unlisted is not None
    assert toy_unlisted.supports("include") is False


def test_load_model_catalog_from_path(tmp_path):
    path = tmp_path / "cat.yaml"
    path.write_text(
        """
apiVersion: mas/v1
kind: LlmModelCatalog
metadata: {name: t, version: "1"}
spec:
  sources: []
  models:
    toy:
      context_window: 8
      settings:
        think: {supported: false}
""",
        encoding="utf-8",
    )
    catalog = load_model_catalog(path)
    assert catalog.info("toy").context_window == 8
    assert catalog.info("toy").supports("think") is False


def test_resolve_model_recursive_simple_chain():
    """Test resolving a simple mapping chain: default -> haiku -> bedrock/..."""
    infra_spec = {
        "models": {
            "mappings": {
                "default": "haiku",
                "haiku": "bedrock/anthropic.claude-haiku-4-5-20251001-v1:0",
            },
            "allowed": [
                "bedrock/anthropic.claude-haiku-4-5-20251001-v1:0",
                "bedrock/anthropic.claude-3-5-sonnet-20241022-v2:0",
            ],
        }
    }

    from mas.library.standard.lib.llm.catalog import resolve_model_recursive

    # Test default resolves through chain
    assert resolve_model_recursive("default", infra_spec) == "bedrock/anthropic.claude-haiku-4-5-20251001-v1:0"

    # Test intermediate also resolves
    assert resolve_model_recursive("haiku", infra_spec) == "bedrock/anthropic.claude-haiku-4-5-20251001-v1:0"

    # Test already-final model stays as-is
    assert (
        resolve_model_recursive("bedrock/anthropic.claude-haiku-4-5-20251001-v1:0", infra_spec)
        == "bedrock/anthropic.claude-haiku-4-5-20251001-v1:0"
    )


def test_resolve_model_recursive_no_mapping():
    """Test model with no mapping stays unchanged."""
    infra_spec = {
        "models": {
            "mappings": {"default": "haiku"},
            "allowed": ["haiku"],
        }
    }

    from mas.library.standard.lib.llm.catalog import resolve_model_recursive

    assert resolve_model_recursive("unknown-model", infra_spec) == "unknown-model"


def test_resolve_model_recursive_cycle_detection():
    """Test that circular references are detected."""
    infra_spec = {
        "models": {
            "mappings": {
                "default": "haiku",
                "haiku": "default",  # Circular!
            },
        }
    }

    import pytest
    from mas.library.standard.lib.llm.catalog import resolve_model_recursive

    with pytest.raises(ValueError, match="Circular model mapping detected"):
        resolve_model_recursive("default", infra_spec)


def test_resolve_model_recursive_no_infra():
    """Test that None infra_spec returns original model name."""
    from mas.library.standard.lib.llm.catalog import resolve_model_recursive

    assert resolve_model_recursive("default", None) == "default"
    assert resolve_model_recursive("my-model", {}) == "my-model"


def test_resolve_model_recursive_empty_model_name():
    """Test that empty model names are handled gracefully."""
    from mas.library.standard.lib.llm.catalog import resolve_model_recursive

    assert resolve_model_recursive(None, {}) is None
    assert resolve_model_recursive("", {}) == ""


def test_claude_entries_carry_thinking_mode_sampling_support_and_pricing():
    catalog = current_catalog()
    no_sampling = [
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-sonnet-5-5",
        "claude-sonnet-5",
        "claude-haiku-5-5",
        "claude-fable-5-2",
        "claude-fable-5-1",
    ]
    for name in no_sampling:
        for alias in (name, f"anthropic/{name}", f"anthropic.{name}", f"vertex_ai/{name}"):
            info = catalog.info(alias)
            assert info is not None and info.name == name
            assert [info.supports(k) for k in ("temperature", "top_p", "top_k")] == [False] * 3
            assert info.context_window == 1_000_000 and info.max_output_tokens == 128000
            assert info.apis == ("anthropic",)
            assert info.supports("prompt_cache_breakpoints") and info.supports("prompt_cache_retention")
    assert catalog.info("claude-fable-5-2").thinking_mode == "always_on"
    assert catalog.info("claude-opus-5-5").thinking_mode == "adaptive"
    assert catalog.info("claude-opus-5-5").pricing["output_per_million_tokens"] == 20
    assert catalog.info("claude-opus-5-5").pricing["cached_input_per_million_tokens"] == 0.2
    assert "cached_input_per_million_tokens" not in catalog.info("claude-opus-5").pricing
    for name in ("claude-opus-4-6", "claude-sonnet-4-6"):
        info = catalog.info(name)
        assert info.supports("temperature") and info.thinking_mode == "adaptive"
        assert info.context_window == 1_000_000 and info.max_output_tokens == 128000
    haiku = catalog.info("claude-haiku-4-5")
    assert haiku.thinking_mode == "budget" and haiku.context_window == 200000 and haiku.max_output_tokens == 64000
    assert haiku.supports("temperature")
    assert catalog.info("gpt-4o").thinking_mode is None


def test_prompt_cache_markers_per_family():
    catalog = current_catalog()
    for name in ("gpt-4o", "gpt-5"):
        info = catalog.info(name)
        assert info.supports("prompt_cache_breakpoints") is False
        assert info.supports("prompt_cache_key") and info.supports("prompt_cache_retention")
    gemini = catalog.info("gemini-2.5-pro")
    assert gemini.supports("prompt_cache_key")
    assert not gemini.supports("prompt_cache_breakpoints") and not gemini.supports("prompt_cache_retention")


def test_thinking_mode_is_parsed_from_a_catalog_file(tmp_path):
    path = tmp_path / "cat.yaml"
    path.write_text(
        'apiVersion: mas/v1\nkind: LlmModelCatalog\nmetadata: {name: t, version: "1"}\n'
        "spec:\n  models:\n    toy:\n      thinking_mode: budget\n",
        encoding="utf-8",
    )
    assert load_model_catalog(path).info("toy").thinking_mode == "budget"


def test_hosted_model_ids_resolve_without_their_routing_decorations() -> None:
    catalog = current_catalog()
    base = catalog.info("claude-sonnet-5-5")
    assert base is not None
    for hosted in (
        "us.anthropic.claude-sonnet-5-5-v1:0",
        "eu.anthropic.claude-sonnet-5-5-v1:0",
        "global.anthropic.claude-sonnet-5-5",
        "anthropic.claude-sonnet-5-5-v2:0",
        "claude-sonnet-5-5@20260101",
        "claude-sonnet-5-5-20260101",
    ):
        assert catalog.info(hosted) is base, hosted
    assert catalog.info("amazon.nova-pro-v1:0") is None


def test_accepts_modality_unknown_model_is_true():
    catalog = current_catalog()
    assert catalog.info("no-such-model") is None
    assert accepts_modality(catalog, "no-such-model", "image") is True
    assert accepts_modality(catalog, "no-such-model", "audio", direction="output") is True


def test_accepts_modality_known_model_without_field_is_true(tmp_path):
    path = tmp_path / "cat.yaml"
    path.write_text(
        'apiVersion: mas/v1\nkind: LlmModelCatalog\nmetadata: {name: t, version: "1"}\n'
        "spec:\n  models:\n    toy:\n      context_window: 8\n",
        encoding="utf-8",
    )
    catalog = load_model_catalog(path)
    assert catalog.info("toy") is not None
    assert catalog.info("toy").modalities is None
    assert accepts_modality(catalog, "toy", "image") is True
    assert accepts_modality(catalog, "toy", "pdf", direction="output") is True


def test_accepts_modality_known_model_with_field_membership(tmp_path):
    path = tmp_path / "cat.yaml"
    path.write_text(
        'apiVersion: mas/v1\nkind: LlmModelCatalog\nmetadata: {name: t, version: "1"}\n'
        "spec:\n  models:\n    toy:\n      aliases: [vendor/toy]\n"
        "      modalities:\n        input: [text, image]\n        output: [text]\n",
        encoding="utf-8",
    )
    catalog = load_model_catalog(path)
    assert accepts_modality(catalog, "toy", "text") is True
    assert accepts_modality(catalog, "toy", "image") is True
    assert accepts_modality(catalog, "toy", "audio") is False
    assert accepts_modality(catalog, "vendor/toy", "image") is True
    assert accepts_modality(catalog, "toy", "text", direction="output") is True
    assert accepts_modality(catalog, "toy", "image", direction="output") is False


def test_load_model_catalog_round_trips_modalities(tmp_path):
    path = tmp_path / "cat.yaml"
    path.write_text(
        'apiVersion: mas/v1\nkind: LlmModelCatalog\nmetadata: {name: t, version: "1"}\n'
        "spec:\n  models:\n    toy:\n      modalities:\n        input: [text, pdf]\n"
        "        output: [text]\n",
        encoding="utf-8",
    )
    info = load_model_catalog(path).info("toy")
    assert info is not None
    assert info.modalities is not None
    assert info.modalities["input"] == ("text", "pdf")
    assert info.modalities["output"] == ("text",)


def test_a_bedrock_inference_profile_id_is_its_catalog_model_and_takes_no_seed() -> None:
    from mas.library.standard.lib.llm.request import SamplingSettings, apply_sampling_payload

    model = "bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0"
    payload = apply_sampling_payload({"model": model}, SamplingSettings({"seed": 7, "temperature": 0.1}), model=model)
    assert payload == {"model": model, "temperature": 0.1}
    other = apply_sampling_payload({"model": "azure/gpt-4o"}, SamplingSettings({"seed": 7}), model="azure/gpt-4o")
    assert other["seed"] == 7
