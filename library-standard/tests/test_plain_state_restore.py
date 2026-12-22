#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Plain-data owners: a restore changes the next recovery, operator, skill, steer, or permit."""

from __future__ import annotations

import time
from pathlib import Path

from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.library.standard.lib.governance.error_recovery import ErrorRecoveryAction, IngressErrorContext
from mas.library.standard.lib.identity import permits
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.library.standard.plugins.governance.backtrack_on_error import BacktrackOnErrorPlugin
from mas.library.standard.plugins.governance.debug_script import DebugScriptPlugin
from mas.library.standard.plugins.hitl.responders import MultiOperatorHitlResponder, OperatorPersona
from mas.runtime.contracts.session_handles import SessionHandles
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.edge.gov_chain import RegisteredIngressPlugin
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.schema.egress import EmitHitlRequest, RequestCtxAssembly
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.session import ManifestRef, Session, SessionLineage
from mas.runtime.state.permits import PERMITS_MAP, store_of


class _Store:
    USES = frozenset({"state.save", "state.restore"})

    def __init__(self) -> None:
        self.payload: dict | None = None

    def save(self, snapshot: dict, *, label: str = "") -> Path:  # noqa: ARG002
        self.payload = snapshot
        return Path("session.checkpoint.json")

    def load_payload(self, path: Path) -> dict:  # noqa: ARG002
        assert self.payload is not None
        return self.payload


def _session(config: KernelConfig, *, ctx: AutoCtxAssembler | None = None, hitl=None) -> Session:
    return Session(
        session_id="s1",
        instance=RuntimeInstance.from_parts(config=config, enable_observability=False, ctx=ctx, hitl=hitl),
        controller=type("C", (), {"_turn": 0, "agent_id": "desk", "restore_turn": lambda self, t: None})(),
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="s1"),
        manifest_ref=ManifestRef.from_content({"name": "desk", "spec": {}}),
    )


def _error(text: str = "boom", retry_count: int = 1) -> IngressErrorContext:
    return IngressErrorContext(
        response_kind="ERROR",
        error_text=text,
        retry_count=retry_count,
        max_retries=3,
    )


def test_load_repeats_the_error_and_requests_backtrack() -> None:
    plugin = BacktrackOnErrorPlugin(repeat_threshold=2)
    config = KernelConfig(agent_id="desk", ingress_governance_plugins=[RegisteredIngressPlugin(plugin=plugin)])
    session = _session(config)
    assert plugin.decide(_error()).action is ErrorRecoveryAction.RETRY
    store = _Store()
    session.checkpoint(store)
    fresh = BacktrackOnErrorPlugin(repeat_threshold=2)
    loaded = KernelConfig(agent_id="desk", ingress_governance_plugins=[RegisteredIngressPlugin(plugin=fresh)])
    loaded.state.restore(store.payload["maps"], in_process=False)
    assert fresh.decide(_error()).action is ErrorRecoveryAction.BACKTRACK


def test_load_picks_the_next_operator() -> None:
    a = OperatorPersona(operator_id="a")
    b = OperatorPersona(operator_id="b")
    responder = MultiOperatorHitlResponder(operators={"a": a, "b": b})
    config = KernelConfig(agent_id="desk")
    session = _session(config, hitl=responder)
    request = EmitHitlRequest(
        request_id=1,
        question="?",
        offered_actions=[HitlResolveChoice.ALLOW],
    )
    assert responder.resolve(request).operator_context["operator_id"] == "a"
    store = _Store()
    session.checkpoint(store)
    fresh = MultiOperatorHitlResponder(operators={"a": a, "b": b})
    loaded = KernelConfig(agent_id="desk")
    RuntimeInstance.from_parts(config=loaded, enable_observability=False, hitl=fresh)
    loaded.state.restore(store.payload["maps"], in_process=False)
    assert fresh.resolve(request).operator_context["operator_id"] == "b"


def test_load_keeps_steer_text_on_the_assembler() -> None:
    ctx = AutoCtxAssembler()
    config = KernelConfig(agent_id="desk")
    session = _session(config, ctx=ctx)
    ctx.complete(RequestCtxAssembly(collect_id="1", operator_context="steer: do not retry"))
    store = _Store()
    session.checkpoint(store)
    fresh_ctx = AutoCtxAssembler()
    loaded = KernelConfig(agent_id="desk")
    RuntimeInstance.from_parts(config=loaded, enable_observability=False, ctx=fresh_ctx)
    loaded.state.restore(store.payload["maps"], in_process=False)
    assert fresh_ctx.injected_context == ["steer: do not retry"]


def test_a_spent_first_breakpoint_does_not_fire_again_after_load() -> None:
    plugin = DebugScriptPlugin(script="break tool_result pay_fare if first\n")
    config = KernelConfig(egress_governance_plugin=plugin, agent_id="desk")
    session = _session(config)
    hits = plugin._matcher.match(on="tool_result", tool="pay_fare")
    assert hits
    store = _Store()
    session.checkpoint(store)
    fresh = DebugScriptPlugin(script="break tool_result pay_fare if first\n")
    loaded = KernelConfig(egress_governance_plugin=fresh, agent_id="desk")
    loaded.state.restore(store.payload["maps"], in_process=False)
    assert fresh._matcher.match(on="tool_result", tool="pay_fare") == ()


def _permit_session(call: int = 7) -> tuple[KernelConfig, Session]:
    config = KernelConfig(agent_id="desk")
    session = _session(config, ctx=AutoCtxAssembler(handles=SessionHandles(agent_id="desk")))
    permits.grant("", "desk", "identity_revoke", call, store=store_of(config.state))
    return config, session


def test_a_checkpoint_carries_no_permit_so_a_load_grants_nothing() -> None:
    """Kills: permits written into a checkpoint file and applied by a load."""
    config, session = _permit_session()
    disk = _Store()
    session.checkpoint(disk)
    assert disk.payload["maps"][PERMITS_MAP] == {}
    loaded = KernelConfig(agent_id="desk")
    loaded.state.restore(disk.payload["maps"], in_process=False)
    assert not permits.take("", "desk", "identity_revoke", 7, store=store_of(loaded.state))
    assert permits.take("", "desk", "identity_revoke", 7, store=store_of(config.state))  # the live one is untouched


def test_a_permit_forged_into_a_checkpoint_file_grants_nothing() -> None:
    """Kills: a hand-edited checkpoint that opens identity_revoke for a call nobody allowed."""
    _config, session = _permit_session()
    disk = _Store()
    session.checkpoint(disk)
    forged = {
        "scope": "",
        "agent": "desk",
        "tool": "identity_revoke",
        "call": "1",
        "issued_at": time.time(),
    }
    disk.payload["maps"][PERMITS_MAP] = {"rows": [forged]}
    loaded = KernelConfig(agent_id="desk")
    loaded.state.restore(disk.payload["maps"], in_process=False)
    assert not permits.take("", "desk", "identity_revoke", 1, store=store_of(loaded.state))


def test_a_spent_permit_stays_spent_and_an_unspent_one_stays_after_an_in_process_backtrack() -> None:
    """Kills: a backtrack that gives a used permit back (it opens a second change) or takes an unused one away."""
    config, session = _permit_session(7)
    store = _Store()
    session.checkpoint(store)  # taken while permit 7 is unspent
    assert permits.take("", "desk", "identity_revoke", 7, store=store_of(config.state))
    permits.grant("", "desk", "identity_revoke", 8, store=store_of(config.state))  # after the checkpoint
    session.backtrack(store, steps=1)
    assert not permits.take("", "desk", "identity_revoke", 7, store=store_of(config.state))
    assert permits.take("", "desk", "identity_revoke", 8, store=store_of(config.state))


def test_restoring_one_session_does_not_take_another_sessions_permit() -> None:
    first = KernelConfig(agent_id="desk")
    other = KernelConfig(agent_id="desk")
    assert first.state.owned(PERMITS_MAP) is not other.state.owned(PERMITS_MAP)
    permits.grant("", "desk", "identity_revoke", 1, store=store_of(first.state))
    permits.grant("", "desk", "identity_revoke", 2, store=store_of(other.state))
    blob = first.state.snapshot()
    first.state.restore(blob, in_process=False)
    assert permits.take("", "desk", "identity_revoke", 2, store=store_of(other.state))
    assert permits.take("", "desk", "identity_revoke", 1, store=store_of(first.state))


def test_a_spent_breakpoint_does_not_fire_again_after_an_in_process_backtrack() -> None:
    plugin = DebugScriptPlugin(script="break tool_result pay_fare if first\n")
    config = KernelConfig(egress_governance_plugin=plugin, agent_id="desk")
    session = _session(config)
    store = _Store()
    session.checkpoint(store)  # taken before the breakpoint fired
    assert plugin._matcher.match(on="tool_result", tool="pay_fare")
    session.backtrack(store, steps=1)
    assert plugin._matcher.match(on="tool_result", tool="pay_fare") == ()  # a rewind does not re-arm it


def test_the_operator_list_is_still_the_first_positional_argument() -> None:
    persona = OperatorPersona(operator_id="a")
    assert list(MultiOperatorHitlResponder({"a": persona}).operators) == ["a"]


def test_a_permit_is_not_taken_after_its_lifetime() -> None:
    config = KernelConfig(agent_id="desk")
    store = store_of(config.state)
    permits.grant("", "desk", "identity_revoke", 7, store=store, clock=lambda: 1000.0)
    assert not permits.take("", "desk", "identity_revoke", 7, store=store, clock=lambda: 1000.0 + permits.TTL_S + 1)
