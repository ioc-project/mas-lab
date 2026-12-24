#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Default retry must not enter the hashed infra pipeline of shipped tutorials."""

from __future__ import annotations

from pathlib import Path

import yaml
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.compose.runner import infra_cache_identity
from mas.lab.benchmark.cache.trace_store import compute_run_hash
from mas.runtime.layers.compose import layer_id
from mas.runtime.layers.defaults import merge_default_steps

_REPO = Path(__file__).resolve().parents[1]


def test_artifact_pins_enter_the_run_hash_and_empty_does_not(tmp_path: Path) -> None:
    resolved = ResolvedInfra(refs=["local"])
    empty = infra_cache_identity(resolved)
    assert "artifact_pins" not in empty
    lock = tmp_path / "mas.lock.yaml"
    digest = "sha256:" + "ab" * 32
    lock.write_text(
        "apiVersion: mas/v1\nkind: ArtifactLock\nartifacts:\n"
        f"  - {{source: team, kind: skill, name: pdf, selector: latest, version: '1.2.0', digest: {digest}}}\n",
        encoding="utf-8",
    )
    with_pins = infra_cache_identity(resolved, workspace_root=tmp_path)
    assert with_pins["artifact_pins"][0]["digest"] == digest
    config = {"agents": [{"id": "a", "llm_model": "m"}]}
    run_input = {"inputs": {"user": "hello"}}
    a = compute_run_hash(config, run_input, "i", 0, {}, infra_info=empty)
    b = compute_run_hash(config, run_input, "i", 0, {}, infra_info=with_pins)
    assert a != b


def test_default_retry_is_not_in_infra_cache_identity() -> None:
    resolved = ResolvedInfra(refs=["standard:openai"], llm_proxy={"api_base": "http://x", "pipeline": []})
    ident = infra_cache_identity(resolved)
    pipeline = ident["llm_proxy"].get("pipeline") or []
    assert all(layer_id(step) != "retry" for step in pipeline if isinstance(step, dict))


def test_wrap_time_retry_does_not_change_compute_run_hash() -> None:
    config = {"agents": [{"id": "a", "llm_model": "m"}]}
    run_input = {"inputs": {"user": "hello"}}
    empty = compute_run_hash(config, run_input, "i", 0, {}, infra_info={"llm_proxy": {"pipeline": []}})
    wrapped = merge_default_steps([], "llm")
    after = compute_run_hash(config, run_input, "i", 0, {}, infra_info={"llm_proxy": {"pipeline": []}})
    assert empty == after
    assert wrapped


def test_shipped_tutorial_hashes_stable_across_empty_infra() -> None:
    """Same tutorial bodies hash the same; wrap-time retry is not in infra_info."""
    hashes = []
    for path in sorted((_REPO / "docs" / "tutorials").glob("*/mas.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        config = {"agents": [{"id": "a", "llm_model": "m"}], "raw": raw}
        run_input = {"inputs": {"user": "hello"}}
        hashes.append(compute_run_hash(config, run_input, str(path), 0, {}, infra_info={"llm_proxy": {"pipeline": []}}))
    assert hashes
    again = []
    for path in sorted((_REPO / "docs" / "tutorials").glob("*/mas.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        config = {"agents": [{"id": "a", "llm_model": "m"}], "raw": raw}
        run_input = {"inputs": {"user": "hello"}}
        again.append(compute_run_hash(config, run_input, str(path), 0, {}, infra_info={"llm_proxy": {"pipeline": []}}))
    assert hashes == again


def test_infra_cache_identity_sees_the_compiled_infra_not_its_files() -> None:
    base = {"api_base": "http://x", "mappings": {"generic-model": "bedrock/haiku"}}
    here = infra_cache_identity(ResolvedInfra(refs=["/a/llm.yaml"], llm_proxy=dict(base)))
    elsewhere = infra_cache_identity(ResolvedInfra(refs=["/b/llm.yaml"], llm_proxy=dict(base)))
    other_model = infra_cache_identity(
        ResolvedInfra(refs=["/a/llm.yaml"], llm_proxy={**base, "mappings": {"generic-model": "azure/gpt-4o"}})
    )
    other_limit = infra_cache_identity(
        ResolvedInfra(refs=["/a/llm.yaml"], llm_proxy={**base, "generation": {"on_truncation": "error"}})
    )
    moved = infra_cache_identity(
        ResolvedInfra(
            refs=["/a/llm.yaml"], llm_proxy={**base, "api_base": "http://y"}, llm_stack=[{"api_base": "http://y"}]
        )
    )
    assert here == elsewhere  # the same infra from another folder is the same infra
    assert "api_base" not in str(moved)  # the same model behind another URL is the same run
    assert here != other_model
    assert here != other_limit  # a limit changes what a run does
