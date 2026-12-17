#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A policy that admits what the schemes issued: one line in the manifest, no list of subjects, linear in the agents."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.authorization import inline_authorizations, uses_issued
from mas.ctl.infra.identity import inline_identities
from mas.ctl.infra.issue import IssueError, issue_subjects
from mas.ctl.secrets import GenerateEntry, build_resolver
from mas.ctl.secrets.per_agent import ensure, set_generation
from mas.library.standard.lib import authorize
from mas.runtime.secrets import set_process_resolver

ROW = {"id": "worker", "scheme": "did-key", "params": {"key": {"per_agent_secret": "agent-key"}, "audience": "x"}}


def infra(ids: list[str], policy: str = "issued") -> ResolvedInfra:
    step = {"type": "identity", "params": {"identity": "worker", "authorize": "who"}}
    return ResolvedInfra(
        agent_chains={i: [dict(step, params=dict(step["params"]))] for i in ids},
        identities={"worker": dict(ROW)},
        authorizations={"who": {"id": "who", "provider": policy}},
    )


@pytest.fixture(autouse=True)
def _reset():
    yield
    set_generation(None)
    set_process_resolver(None)


def bind(resolved: ResolvedInfra, directory: Path) -> ResolvedInfra:
    resolver = build_resolver(directory=directory, store="file", generate=(GenerateEntry("agent-key", "ed25519-seed"),))
    set_process_resolver(resolver)
    bound = inline_identities(resolved)
    assert bound is not None
    ensure(bound.per_agent_secrets)
    bound = dataclasses.replace(bound, issued=issue_subjects(bound))
    return inline_authorizations(bound) or bound


def decide(step: dict[str, Any], subject: str) -> bool:
    policy = authorize.build(step["params"]["authorize"])
    return asyncio.run(policy.decide(subject, {})).allow


def test_the_policy_admits_exactly_the_agents_that_were_issued(tmp_path: Path) -> None:
    """Kills: a policy that admits any key; one that admits no issued agent; a list written in the manifest."""
    bound = bind(infra(["w-1", "w-2", "w-3"]), tmp_path)
    dids = {a: d for a, per in bound.issued.items() for d in per.values()}
    assert len(set(dids.values())) == 3 and all(d.startswith("did:key:z") for d in dids.values())
    step = bound.agent_chains["w-1"][0]
    for did in dids.values():
        assert decide(step, did)
    assert not decide(step, "did:key:zStranger")
    assert not decide(step, "")


def test_no_policy_that_asks_for_issuing_means_no_issuing(tmp_path: Path) -> None:
    """Kills: a bind that reads every key although no policy needs the subjects."""
    assert not uses_issued(infra(["a"], policy="any-authenticated"))
    assert uses_issued(infra(["a"]))


def test_a_scheme_that_cannot_issue_is_named_without_a_value(tmp_path: Path) -> None:
    resolved = infra(["a"])
    set_process_resolver(build_resolver(directory=tmp_path, store="file", generate=()))
    bound = inline_identities(resolved)
    assert bound is not None  # the per-agent secret was never made
    with pytest.raises(IssueError, match="agent 'a', record 'worker'"):
        issue_subjects(bound)


@pytest.mark.parametrize("count", [1000, 5000])
def test_count_agents_share_one_list_and_one_set(tmp_path: Path, count: int) -> None:
    """Kills: a quadratic bind (a copy of the subjects per agent); a missing subject."""
    ids = [f"worker-{i}" for i in range(1, count + 1)]
    t0 = time.perf_counter()
    bound = bind(infra(ids), tmp_path)
    elapsed = time.perf_counter() - t0
    lists = {id(bound.agent_chains[a][0]["params"]["authorize"]["policies"]["who"]["params"]["subjects"]) for a in ids}
    assert len(lists) == 1
    subjects = bound.agent_chains[ids[0]][0]["params"]["authorize"]["policies"]["who"]["params"]["subjects"]
    assert len(subjects) == count
    first = authorize.build(bound.agent_chains[ids[0]][0]["params"]["authorize"])
    last = authorize.build(bound.agent_chains[ids[-1]][0]["params"]["authorize"])
    assert first.subjects() is last.subjects()  # built once for every agent
    assert elapsed < 120
