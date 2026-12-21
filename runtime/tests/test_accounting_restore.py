#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Call counts survive a checkpoint load, stay up after an in-process backtrack, and count a call run again."""

from __future__ import annotations

import json
from pathlib import Path

from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.session import ManifestRef, Session, SessionLineage
from mas.runtime.state.accounting import ACCOUNTING_MAP, Accounting


class _Store:
    USES = frozenset({"state.save", "state.restore"})

    def __init__(self) -> None:
        self.payload: dict | None = None

    def save(self, snapshot: dict, *, label: str = "") -> Path:  # noqa: ARG002
        self.payload = json.loads(json.dumps(snapshot))
        return Path("session.checkpoint.json")

    def load_payload(self, path: Path) -> dict:  # noqa: ARG002
        assert self.payload is not None
        return self.payload


def _session() -> tuple[Session, RuntimeInstance, Accounting]:
    config = KernelConfig()
    instance = RuntimeInstance.from_parts(config=config, enable_observability=False)
    session = Session(
        session_id="s1",
        instance=instance,
        controller=type("C", (), {"_turn": 0, "agent_id": "agent", "restore_turn": lambda self, t: None})(),
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="s1"),
        manifest_ref=ManifestRef.from_content({"name": "agent", "spec": {}}),
    )
    accounting = config.state.owned(ACCOUNTING_MAP)
    assert isinstance(accounting, Accounting)
    return session, instance, accounting


def test_a_load_in_a_new_session_restores_the_counts() -> None:
    session, instance, _ = _session()
    instance.run_user_text("one")
    instance.run_user_text("two")
    store = _Store()
    session.checkpoint(store)
    fresh = KernelConfig()
    RuntimeInstance.from_parts(config=fresh, enable_observability=False)
    fresh.state.restore(store.payload["maps"], in_process=False)
    restored = fresh.state.owned(ACCOUNTING_MAP)
    assert isinstance(restored, Accounting)
    assert restored.count("LLM_CALL") == 2


def test_an_in_process_backtrack_keeps_the_counts_of_the_calls_made() -> None:
    session, instance, accounting = _session()
    instance.run_user_text("one")
    store = _Store()
    session.checkpoint(store)
    instance.run_user_text("two")
    session.backtrack(store, steps=1)
    assert accounting.count("LLM_CALL") == 2


def test_a_call_run_again_after_a_backtrack_is_counted_again() -> None:
    session, instance, accounting = _session()
    instance.run_user_text("one")
    store = _Store()
    session.checkpoint(store)
    instance.run_user_text("two")
    session.backtrack(store, steps=1)
    instance.run_user_text("two again")
    instance.run_user_text("three")
    assert accounting.count("LLM_CALL") == 4
