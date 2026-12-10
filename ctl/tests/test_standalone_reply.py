#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An agent served alone has a ``reply`` tool without peers, and what it says goes where the server sets it."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
from mas.runtime.boundary.agentcomm.protocol import bound_inbound
from mas.runtime.engine.leaf import leaf_engine


def _instance(send_api: list[str] | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "ci-test-unused")
    spec: dict[str, Any] = {"models": [{"id": "main", "model": "gpt-4o"}]}
    if send_api is not None:
        spec["communication"] = {"send_api": send_api}
    instance, _store = instantiate_runtime(
        InstantiationOptions(
            agent_manifest={"metadata": {"name": "solo"}, "spec": spec},
            manifest_dir=tmp_path,
            resolved_infra=resolve_infra_refs(["standard:openai"], anchor=tmp_path),
            enable_observability=False,
        )
    )
    return leaf_engine(instance.driver.engine)


def test_a_lone_agent_with_reply_says_to_the_sender_of_its_message(tmp_path: Path, monkeypatch) -> None:
    leaf = _instance(["reply"], tmp_path, monkeypatch)
    said: list[tuple[str, str, str]] = []
    leaf.delegation.answers = lambda to, sender, text, **_: said.append((to, sender, text))
    assert leaf.delegation.offers_api_tool("reply")
    with bound_inbound(sender="alice", intent="task"):
        out = asyncio.run(leaf.delegation.acall_delegate_tool("reply", {"message": "hello"}, ctx=None))
    assert out == "delivered" and [(to, text) for to, _agent, text in said] == [("user:alice", "hello")]


def test_a_lone_agent_without_a_send_api_gets_no_delegation(tmp_path: Path, monkeypatch) -> None:
    assert _instance(None, tmp_path, monkeypatch).delegation is None
