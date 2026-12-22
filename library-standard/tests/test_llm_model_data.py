#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The prompt-cache model data: lookup rules and the shipped file."""

from __future__ import annotations

import json
import re
from pathlib import Path

from mas.library.standard.lib.llm.model_data import load_model_data, model_facts


def _write(tmp_path: Path, models: dict) -> Path:
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"metadata": {"version": "2026.01.01"}, "spec": {"models": models}}), encoding="utf-8")
    return path


def test_a_model_is_found_by_key_provider_free_name_and_region_free_name(tmp_path: Path) -> None:
    data = load_model_data(
        _write(
            tmp_path,
            {
                "azure/gpt-x": {"caching": True, "mode": "automatic", "price": {"read": 1.0}},
                "gpt-x": {"caching": True, "mode": "explicit"},
                "bedrock/us.vendor.model-y-v1:0": {"mode": "explicit", "min_tokens": 1024},
            },
        )
    )
    assert data.version == "2026.01.01"
    assert data.model_facts("azure/gpt-x").mode == "automatic"
    assert data.model_facts("openai/gpt-x").mode == "explicit"  # the vendor's own key beats a host's copy
    assert data.model_facts("vendor.model-y").min_tokens == 1024
    assert data.model_facts("azure/gpt-x").price == {"read": 1.0}
    assert data.model_facts("nothing-like-it") is None
    assert data.model_facts(None) is None and data.model_facts("  ") is None


def test_a_missing_file_is_no_data(tmp_path: Path) -> None:
    data = load_model_data(tmp_path / "absent.json")
    assert data.models == {} and data.model_facts("claude-sonnet-4-5") is None


def test_the_shipped_file_is_well_formed_and_knows_the_two_families() -> None:
    from mas.library.standard.lib.llm.model_data import default_model_data

    data = default_model_data()
    assert re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", data.version)
    assert {facts.mode for facts in data.models.values()} <= {None, "explicit", "automatic"}
    assert all(value >= 0 for facts in data.models.values() for value in facts.price.values())
    assert model_facts("claude-sonnet-4-5").mode == "explicit"
    assert model_facts("gpt-4o").mode == "automatic"


def test_the_default_markers_follow_the_catalog_then_the_data() -> None:
    from mas.library.standard.lib.llm.model_data import CacheMarkers, cache_marker_default

    assert cache_marker_default("gpt-4o").markers is False  # the catalog lists it and marks breakpoints unsupported
    assert cache_marker_default("claude-sonnet-4-5").markers is True  # from the data: the catalog does not list it
    unlisted = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
    assert cache_marker_default(unlisted) == CacheMarkers(True, "model data")
    assert cache_marker_default("no-source-knows-this-model") == CacheMarkers(None, "protocol default")


def test_the_record_holds_the_facts_the_version_and_the_markers() -> None:
    from mas.library.standard.lib.llm.model_data import DEFAULT_CACHE_BREAKPOINTS, cache_record, default_model_data

    unlisted = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
    record = cache_record(unlisted)
    assert record["data_version"] == default_model_data().version
    assert record["mode"] == "explicit" and record["decided_by"] == "model data"
    assert record["prompt_cache_breakpoints"] == DEFAULT_CACHE_BREAKPOINTS
    listed = cache_record("claude-sonnet-4-6")  # the curated catalog lists it
    assert listed["decided_by"] == "model catalog" and listed["prompt_cache_breakpoints"] == DEFAULT_CACHE_BREAKPOINTS
    refused = cache_record("gpt-4o")
    assert refused["prompt_cache_breakpoints"] is False and refused["decided_by"].startswith("model catalog")
    assert cache_record("no-source-knows-this-model") == {
        "data_version": default_model_data().version,
        "decided_by": "protocol default",
    }  # nothing known: no markers written, the protocol default applies
    own = cache_record(unlisted, {"system": True})
    assert "prompt_cache_breakpoints" not in own and own["decided_by"] == "spec.models[].prompt_cache_breakpoints"


def test_a_run_takes_the_markers_from_the_record_and_not_from_the_data(monkeypatch) -> None:
    from mas.library.standard.lib.llm import model_data as llm_model_data
    from mas.library.standard.lib.llm.request import apply_sampling_payload, sampling_settings_from_entry

    unlisted = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
    record = llm_model_data.cache_record(unlisted)
    row = {"id": "main", "model": unlisted, "model_data": record}
    assert sampling_settings_from_entry(row).get("prompt_cache_breakpoints") == record["prompt_cache_breakpoints"]

    # a newer data file that says the opposite changes nothing for a compiled row
    monkeypatch.setattr(llm_model_data, "default_model_data", lambda: llm_model_data.ModelData(version="9", models={}))
    assert sampling_settings_from_entry(row).get("prompt_cache_breakpoints") == record["prompt_cache_breakpoints"]

    own = {**row, "prompt_cache_breakpoints": False}  # a value on the row itself wins over the record
    assert sampling_settings_from_entry(own).get("prompt_cache_breakpoints") is False
    assert "prompt_cache_breakpoints" not in sampling_settings_from_entry({"model": unlisted}).values  # no record, none

    # not a wire field: no protocol sends it to a provider
    settings = sampling_settings_from_entry(row)
    assert "prompt_cache_breakpoints" not in apply_sampling_payload({}, settings, model=unlisted)


def test_the_context_window_comes_from_the_catalog_then_the_data(tmp_path: Path) -> None:
    from mas.library.standard.lib.llm.model_data import known_context_window

    path = _write(tmp_path, {"only-here": {"context_window": 4096}, "no-window": {"caching": True}})
    data = load_model_data(path)
    assert data.model_facts("only-here").context_window == 4096
    assert data.model_facts("no-window").context_window is None
    assert known_context_window("claude-sonnet-4-5") and known_context_window("claude-sonnet-4-5") > 0
    assert known_context_window("no-source-knows-this-model") is None


def test_a_model_the_data_knows_resolves_its_window_without_the_fallback() -> None:
    from mas.library.standard.lib.llm.output_limits import resolve_output_limits

    limits = resolve_output_limits({}, model="claude-sonnet-4-5", window_fallback=False)
    assert limits.context_window and limits.context_window != 128000
