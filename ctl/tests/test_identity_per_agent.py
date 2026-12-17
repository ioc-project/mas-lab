#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``per_agent: true`` on a secret reference: one secret per agent, made by ctl, nothing listed by hand."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.identity import IdentityBindError, inline_identities
from mas.ctl.secrets import GenerateEntry, build_resolver
from mas.ctl.secrets.per_agent import Generation, ensure, set_generation
from mas.ctl.validate.validator import validate_data
from mas.runtime.secrets import SecretRef

ROW = {"id": "worker", "scheme": "did-key", "params": {"key": {"per_agent_secret": "agent-key"}}}


def chain_step() -> dict[str, Any]:
    return {"type": "identity", "params": {"identity": "worker"}}


def resolved_for(ids: list[str], row: dict[str, Any] = ROW) -> ResolvedInfra:
    return ResolvedInfra(agent_chains={i: [chain_step()] for i in ids}, identities={"worker": dict(row)})


@pytest.fixture(autouse=True)
def _no_generation():
    set_generation(None)
    yield
    set_generation(None)


def test_each_agent_gets_the_plain_reference_of_its_own_secret() -> None:
    """Kills: one shared name for every agent; per_agent left in the reference the runtime parses."""
    bound = inline_identities(resolved_for(["Worker-1", "worker-2"]))
    assert bound is not None
    keys = {a: bound.agent_chains[a][0]["params"]["params"]["key"] for a in bound.agent_chains}
    assert keys == {"Worker-1": SecretRef(name="agent-key-worker-1"), "worker-2": SecretRef(name="agent-key-worker-2")}
    assert set(bound.per_agent_secrets) == {"agent-key-worker-1", "agent-key-worker-2"}


def test_the_record_row_is_not_changed() -> None:
    """Kills: a bound agent rewriting the shared row for the next one."""
    inline_identities(resolved_for(["a", "b"]))
    assert ROW["params"]["key"] == {"per_agent_secret": "agent-key"}


def test_long_form_keeps_its_key() -> None:
    row = {**ROW, "params": {"key": {"per_agent_secret": {"name": "agent-key", "key": "seed"}}}}
    bound = inline_identities(resolved_for(["a"], row))
    assert bound is not None
    assert bound.agent_chains["a"][0]["params"]["params"]["key"] == SecretRef(name="agent-key-a", key="seed")


def test_ids_that_differ_only_in_case_are_refused() -> None:
    """Kills: two agents silently sharing one key."""
    with pytest.raises(IdentityBindError, match="both derive"):
        inline_identities(resolved_for(["Worker", "worker"]))


def test_a_shared_step_with_a_per_agent_record_is_refused() -> None:
    """Kills: a process-wide identity step quietly given the secret of nobody."""
    resolved = ResolvedInfra(
        llm_stack=[{"layer": "identity", "params": {"identity": "worker"}}], identities={"worker": dict(ROW)}
    )
    with pytest.raises(IdentityBindError, match="no agent"):
        inline_identities(resolved)


def test_a_plain_record_is_unchanged_and_lists_nothing() -> None:
    row = {"id": "worker", "scheme": "did-key", "params": {"key": {"secret": "shared-key"}}}
    bound = inline_identities(resolved_for(["a", "b"], row))
    assert bound is not None and bound.per_agent_secrets == {}
    assert bound.agent_chains["b"][0]["params"]["params"]["key"] == {"secret": "shared-key"}


def test_the_schema_accepts_per_agent_and_refuses_a_loose_flag() -> None:
    def doc(key: Any) -> dict[str, Any]:
        return {
            "apiVersion": "infra/v1",
            "kind": "Identity",
            "metadata": {"name": "ids"},
            "spec": {"identities": [{"id": "worker", "scheme": "did-key", "params": {"key": key}}]},
        }

    assert validate_data(doc({"per_agent_secret": "agent-key"}), kind="infra", source="t").ok
    bad = validate_data(doc({"per_agent_secret": 7}), kind="infra", source="t")
    assert not bad.ok


@pytest.mark.parametrize("count", [1000, 5000])
def test_count_agents_get_one_generated_key_each_in_linear_time(tmp_path: Path, count: int) -> None:
    """Kills: a quadratic bind; a key per agent written by hand; a missing generate step; a shared key."""
    entries = (GenerateEntry("agent-key", "ed25519-seed"),)
    build_resolver(directory=tmp_path / "s", store="file", generate=entries)
    ids = [f"worker-{i}" for i in range(1, count + 1)]
    t0 = time.perf_counter()
    bound = inline_identities(resolved_for(ids))
    assert bound is not None
    assert len(bound.per_agent_secrets) == count
    made = ensure(bound.per_agent_secrets)
    elapsed = time.perf_counter() - t0
    assert made == count
    files = sorted(p.name for p in (tmp_path / "s").iterdir() if not p.name.startswith(".") and p.name != "agent-key")
    assert files == sorted(f"agent-key-worker-{i}" for i in range(1, count + 1))
    assert len({(tmp_path / "s" / f).read_bytes() for f in files}) == count
    assert ensure(bound.per_agent_secrets) == 0  # a second bind keeps what exists
    assert elapsed < 60


def test_a_base_name_with_no_generate_entry_is_left_to_the_operator(tmp_path: Path) -> None:
    bound = inline_identities(resolved_for(["a"]))
    assert bound is not None
    assert ensure(bound.per_agent_secrets, Generation(tmp_path / "none", ())) == 0
    assert not (tmp_path / "none").exists()
