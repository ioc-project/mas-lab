#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Identity hold and revocation survive a checkpoint load; revocation is never undone by backtrack."""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.library.standard.lib.identity import holders
from mas.library.standard.plugins.identity.guard import IdentityGuard
from mas.library.standard.plugins.identity.layer import IdentityLayer
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.session import ManifestRef, Session, SessionLineage
from mas.runtime.state.registry import StateRegistry, plugin_map_name
from mas.testkit.mocks.scripted import IDENTITY_ID, MockScripted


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


def _session(config: KernelConfig) -> Session:
    return Session(
        session_id="s1",
        instance=RuntimeInstance.from_parts(config=config, enable_observability=False),
        controller=type("C", (), {"_turn": 0, "agent_id": "desk", "restore_turn": lambda self, t: None})(),
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="s1"),
        manifest_ref=ManifestRef.from_content({"name": "desk", "spec": {}}),
    )


def _hold(guard: IdentityGuard, config: KernelConfig, cid: int | str = 7, *, approved: bool = False) -> GovDecision:
    return guard.evaluate_egress(
        EgressIntentView(
            op="TOOL_CALL",
            destructive=False,
            correlation_id=cid,
            tool_name="identity_delegate",
            hitl_approved=approved,
        ),
        config=config,
    )[0]


def test_a_checkpoint_file_cannot_approve_a_hold() -> None:
    """Kills: a guard that keeps its own record of asked holds, which a hand-edited checkpoint could fill in."""
    guard = IdentityGuard(allow={"identity_delegate": "hold"})
    config = KernelConfig(egress_governance_plugin=guard, hitl_on_tool=True, agent_id="desk")
    session = _session(config)
    assert _hold(guard, config) is GovDecision.HITL
    store = _Store()
    session.checkpoint(store)
    assert not [name for name in store.payload["maps"] if "identity_guard" in name]  # the guard holds no state
    forged = dict(store.payload["maps"])
    forged[plugin_map_name(guard.plugin_id, agent_id="desk")] = {"held": {"$set": [{"$tuple": ["desk", "7"]}]}}
    fresh = IdentityGuard(allow={"identity_delegate": "hold"})
    loaded = KernelConfig(egress_governance_plugin=fresh, hitl_on_tool=True, agent_id="desk")
    loaded.state.restore(forged, in_process=False)
    assert _hold(fresh, loaded) is GovDecision.HITL  # the hold still needs its answer


def test_a_human_approval_covers_the_one_call_it_was_given_for() -> None:
    """Kills: an approval that is remembered (a second ask for the call passes) or ignored."""
    guard = IdentityGuard(allow={"identity_delegate": "hold"})
    config = KernelConfig(egress_governance_plugin=guard, hitl_on_tool=True, agent_id="desk")
    assert _hold(guard, config, approved=True) is GovDecision.ALLOW
    assert _hold(guard, config) is GovDecision.HITL  # the next ask of the same call is a new hold
    assert _hold(guard, config, approved=True) is GovDecision.ALLOW


def test_in_process_backtrack_asks_again_for_a_hold_taken_after_the_checkpoint() -> None:
    guard = IdentityGuard(allow={"identity_delegate": "hold"})
    config = KernelConfig(egress_governance_plugin=guard, hitl_on_tool=True, agent_id="desk")
    session = _session(config)
    store = _Store()
    session.checkpoint(store)
    assert _hold(guard, config) is GovDecision.HITL
    session.backtrack(store, steps=1)
    assert _hold(guard, config) is GovDecision.HITL


def test_a_layer_built_after_the_session_binds_picks_up_a_pending_revocation() -> None:
    """The session binds its registry to the run's scope; a layer built later declares its wallet into it."""
    holders.reset()
    registry = StateRegistry()
    registry.restore(
        {plugin_map_name("identity", agent_id="desk", instance="rec"): {"revoked": {"$set": [IDENTITY_ID]}}},
        in_process=False,
    )
    holders.bind_state("run-1", "desk", registry)
    layer = IdentityLayer(
        identity="rec",
        scheme="scripted",
        params={},
        schemes={"scripted": MockScripted},
        agent_id="desk",
        holder_scope="run-1",
    )
    assert layer.caller.is_revoked(IDENTITY_ID)
    holders.reset()


def test_a_layer_of_another_run_is_not_declared_into_this_session() -> None:
    holders.reset()
    registry = StateRegistry()
    holders.bind_state("run-1", "desk", registry)
    IdentityLayer(
        identity="rec",
        scheme="scripted",
        params={},
        schemes={"scripted": MockScripted},
        agent_id="desk",
        holder_scope="run-2",
    )
    assert not registry.has(plugin_map_name("identity", agent_id="desk", instance="rec"))
    holders.reset()


def test_a_hold_is_asked_whatever_the_correlation_id_looks_like() -> None:
    guard = IdentityGuard(allow={"identity_delegate": "hold"})
    config = KernelConfig(egress_governance_plugin=guard, hitl_on_tool=True, agent_id="desk")
    assert _hold(guard, config, cid="call-7") is GovDecision.HITL  # it used to work, and must not fail closed
    assert _hold(guard, config, cid="call-7", approved=True) is GovDecision.ALLOW
