#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a checkpoint keeps, proved on the production path.

Every test builds the agent with ``instantiate_runtime`` (or ``RuntimeInstance`` for the embedded case), takes a
checkpoint through the session, builds a NEW agent the same way and restores into it with
``SessionManager.restore_checkpoint`` (the call ``chat --load-checkpoint`` makes). No test declares a map itself.
"""

from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path
from typing import Any

import pytest
from mas.ctl.adapters.checkpoint import JsonCheckpointStore
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.executor.mas_session import open_single_agent_chains
from mas.ctl.infra.bind import bind_flavour
from mas.ctl.infra.identity import inline_identities
from mas.ctl.infra.resolve import resolve_infra_refs
from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
from mas.ctl.session.manager import SessionManager
from mas.library.standard.lib.identity import holders, permits
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
from mas.runtime.contracts.session_handles import SessionHandles
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.session import Session
from mas.runtime.state import StateCodecError
from mas.runtime.state.permits import store_of

AGENT = "agent"


class _Controller:
    def __init__(self) -> None:
        self.agent_id = AGENT

    def restore_turn(self, turn: int) -> None:  # noqa: ARG002
        return None


@pytest.fixture(autouse=True)
def _workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "ci-test-unused")
    holders.reset()
    yield
    holders.reset()


def _manifest(**spec: Any) -> dict[str, Any]:
    return {"metadata": {"name": AGENT}, "spec": {"models": [{"id": "main", "model": "gpt-4o"}], **spec}}


def _boot(tmp_path: Path, manifest: dict[str, Any], resolved: ResolvedInfra | None = None) -> RuntimeInstance:
    instance, _store = instantiate_runtime(
        InstantiationOptions(
            agent_manifest=manifest,
            manifest_dir=tmp_path,
            resolved_infra=resolved or resolve_infra_refs(["standard:openai"], anchor=tmp_path),
            enable_observability=False,
        )
    )
    return instance


def _manager(tmp_path: Path) -> SessionManager:
    return SessionManager(checkpoint_store=JsonCheckpointStore(tmp_path / "checkpoints"))


def _managed(manager: SessionManager, instance: RuntimeInstance, manifest: dict[str, Any]) -> Session:
    return manager.create(instance, _Controller(), manifest, session_id="s1")


def _save(manager: SessionManager, session: Session) -> Path:
    return session.checkpoint(manager.checkpoint_store, label="c")


def _load(tmp_path: Path, manifest: dict[str, Any], path: Path, resolved: ResolvedInfra | None = None) -> Session:
    """A new process in miniature: a new manager, a new agent, the checkpoint restored as ``chat`` does it."""
    manager = _manager(tmp_path)
    session = _managed(manager, _boot(tmp_path, manifest, resolved), manifest)
    return manager.restore_checkpoint(session, path, manifest_content=manifest)


# --- identity: a revocation is never undone ------------------------------------------------------------------------


def _identity_infra(tmp_path: Path) -> ResolvedInfra:
    """The infra of a run with one identity layer on the model call; every resolve stamps a new run scope."""
    resolved = resolve_infra_refs(["standard:openai"], anchor=tmp_path)
    step = {"layer": "identity", "for": ["llm"], "per": "destination", "priority": 10, "params": {"identity": "desk"}}
    row = {"id": "desk", "scheme": "none", "params": {}}
    resolved = dataclasses.replace(resolved, identities={"desk": row}, agent_llm_pipelines={AGENT: [step]})
    return inline_identities(resolved)


def _wallet(resolved: ResolvedInfra):
    (wallet,) = holders.wallets(AGENT, "desk", resolved.identity_scope)
    return wallet


def test_a_revocation_survives_a_load_in_a_new_run_and_tells_the_listeners(tmp_path: Path) -> None:
    manifest = _manifest()
    first = _identity_infra(tmp_path)
    manager = _manager(tmp_path)
    session = _managed(manager, _boot(tmp_path, manifest, first), manifest)
    _wallet(first).notify_revoked("badge-1")
    path = _save(manager, session)

    second = _identity_infra(tmp_path)  # another run: another scope token, another wallet
    assert second.identity_scope != first.identity_scope
    manager2 = _manager(tmp_path)
    reborn = _managed(manager2, _boot(tmp_path, manifest, second), manifest)
    heard: list[str] = []
    wallet = _wallet(second)
    wallet.on_revoked(heard.append)
    assert not wallet.is_revoked("badge-1")
    manager2.restore_checkpoint(reborn, path, manifest_content=manifest)
    assert wallet.is_revoked("badge-1")
    assert heard == ["badge-1"]  # open sessions of the layer hear it, as for a live revocation


def test_a_backtrack_does_not_un_revoke(tmp_path: Path) -> None:
    manifest = _manifest()
    resolved = _identity_infra(tmp_path)
    manager = _manager(tmp_path)
    session = _managed(manager, _boot(tmp_path, manifest, resolved), manifest)
    _save(manager, session)
    _wallet(resolved).notify_revoked("badge-1")
    session.backtrack(manager.checkpoint_store, steps=1)
    assert _wallet(resolved).is_revoked("badge-1")


# --- skills: an activated skill is not injected again --------------------------------------------------------------


def _skill_manifest(tmp_path: Path) -> dict[str, Any]:
    skill = tmp_path / "skills" / "code-review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: code-review\ndescription: Reviews code.\n---\n# code-review\n\nCheck the diff.\n", encoding="utf-8"
    )
    return _manifest(skills=["code-review"])


def _activate(instance: RuntimeInstance) -> dict[str, Any]:
    from mas.library.skills.plugins.sk_tools import SkillToolsPlugin

    return SkillToolsPlugin().on_execute_tool("activate_skill", {"name": "code-review"}, ctx=instance.driver.ctx)


def _pinned(instance: RuntimeInstance) -> list[str]:
    return [part.content for part in instance.driver.ctx.handles.activated_skills_plugin.collect_context()]


def test_an_activated_skill_is_not_injected_again_after_a_load(tmp_path: Path) -> None:
    manifest = _skill_manifest(tmp_path)
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    session = _managed(manager, instance, manifest)
    first = _activate(instance)
    assert "Check the diff." in first["content"] and not first.get("already_activated")
    path = _save(manager, session)

    loaded = _load(tmp_path, manifest, path)
    reborn = loaded.instance
    assert reborn.driver.ctx.handles.skill_session_state.is_activated("code-review")
    assert _activate(reborn)["already_activated"]  # a load does not give the model the body twice
    assert len(_pinned(reborn)) == 1 and "Check the diff." in _pinned(reborn)[0]


def test_a_skill_the_user_kept_comes_back_in_the_prompt_once(tmp_path: Path) -> None:
    manifest = _skill_manifest(tmp_path)
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    session = _managed(manager, instance, manifest)
    ctx = instance.driver.ctx
    assert isinstance(ctx, AutoCtxAssembler)
    ctx.keep_context("[skill] Check the diff.")
    path = _save(manager, session)
    session.backtrack(manager.checkpoint_store, steps=1)  # in-process: nothing doubles
    assert ctx.injected_context.count("[skill] Check the diff.") == 1
    reborn = _load(tmp_path, manifest, path).instance.driver.ctx
    assert reborn.injected_context.count("[skill] Check the diff.") == 1


# --- group inboxes -------------------------------------------------------------------------------------------------


def _group_infra() -> ResolvedInfra:
    rows = {"desk-group": {"protocol": "local-group", "identity": "acme/lab/desk", "usage": ["connect", "listen"]}}
    return bind_flavour(
        ResolvedInfra(applications=rows),
        {"bind": {"agent_comm": ["desk-group"], "usage": ["connect", "listen"]}},
        agent_ids=[AGENT],
    )


def _link_of(handle: Any, agent: str) -> Any:
    """The local-group link of ``agent`` at the bottom of its stack."""
    return handle.link(agent)._layers[0].link


def _inbox_item(chains: Any, agent: str) -> Any:
    handle = next(iter(chains.values()))
    link = _link_of(handle, agent)
    return chains.hosts[agent].mailbox.queue.pop(link.session_id or "", agent_id=link.instance)


def test_a_queued_group_message_is_delivered_after_a_load(tmp_path: Path) -> None:
    manifest = _manifest()
    resolved = _group_infra()
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    session = _managed(manager, instance, manifest)
    chains = open_single_agent_chains(instance, AGENT, resolved, manifest=manifest)
    try:
        (handle,) = chains.values()
        peer = _link_of(handle, "peer")
        peer.create_channel("room", members=[AGENT])
        peer.publish("room", "hold this")
        path = _save(manager, session)
    finally:
        chains.close()

    manager2 = _manager(tmp_path)
    instance2 = _boot(tmp_path, manifest)
    reborn = _managed(manager2, instance2, manifest)
    manager2.restore_checkpoint(reborn, path, manifest_content=manifest)  # before the chain exists, as in chat
    chains2 = open_single_agent_chains(instance2, AGENT, resolved, manifest=manifest)
    try:
        (handle2,) = chains2.values()
        item = _inbox_item(chains2, AGENT)
        assert item is not None and item.envelope is not None and "hold this" in item.envelope.body
    finally:
        chains2.close()


# --- a tool that keeps state -------------------------------------------------------------------------------------

_ONCE_TOOL = """
from dataclasses import dataclass
from mas.runtime.state import PluginState, state_field
from mas.runtime.state.fields import Stateful


@dataclass
class OnceState(PluginState):
    used: bool = state_field(False)


class OnceTool(Stateful):
    plugin_id = "once"

    def __init__(self):
        self.state = OnceState()

    def on_collect_tools(self, **_):
        return [{"name": "once", "description": "Works once.", "parameters": {"type": "object", "properties": {}}}]

    def call_tool(self, name, arguments, **_):
        if self.state.used:
            return {"result": "refused"}
        self.state.used = True
        return {"result": "ok"}
"""

_ONCE_YAML = """apiVersion: mas/v1
kind: Tool
metadata: {name: once, description: Works once., version: "1.0.0"}
spec:
  description: Works once.
  parameters: []
  impl: {kind: python, module_path: ./once.py, class_name: OnceTool}
"""


def _once_tool(instance: RuntimeInstance) -> Any:
    local = next(p for p in instance.driver.engine.tool_provider._registry.providers() if p._tool_instances)
    return local._tool_instances[0]


def test_a_stateful_tool_keeps_its_state_through_a_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # the checkpoint validator resolves the tool ref from here
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "once.py").write_text(_ONCE_TOOL, encoding="utf-8")
    (tmp_path / "tools" / "once.tool.yaml").write_text(_ONCE_YAML, encoding="utf-8")
    manifest = _manifest(tools=[{"ref": "tools/once.tool.yaml"}])
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    session = _managed(manager, instance, manifest)
    assert _once_tool(instance).call_tool("once", {}) == {"result": "ok"}
    path = _save(manager, session)

    reborn = _load(tmp_path, manifest, path).instance
    assert _once_tool(reborn).call_tool("once", {}) == {"result": "refused"}


# --- semantic memory rows ------------------------------------------------------------------------------------------


def _embedded() -> tuple[RuntimeInstance, SemanticMemoryPlugin]:
    """An agent that embeds a ``:memory:`` semantic memory in its context assembler."""
    plugin = SemanticMemoryPlugin()
    plugin.agent_id = AGENT
    ctx = AutoCtxAssembler(handles=SessionHandles(agent_id=AGENT))
    ctx.plugin_collection.register(plugin)
    return RuntimeInstance.from_parts(ctx=ctx, enable_observability=False), plugin


def test_semantic_memory_rows_come_back_after_a_load(tmp_path: Path) -> None:
    manifest = _manifest()
    manager = _manager(tmp_path)
    instance, plugin = _embedded()
    session = _managed(manager, instance, manifest)
    plugin.index_document("note", "the secret token is alpha")
    path = _save(manager, session)

    manager2 = _manager(tmp_path)
    instance2, plugin2 = _embedded()
    reborn = _managed(manager2, instance2, manifest)
    assert plugin2.search("secret") == []
    manager2.restore_checkpoint(reborn, path, manifest_content=manifest)
    assert any("alpha" in str(row.get("text") or "") for row in plugin2.search("secret"))


def test_a_checkpoint_taken_before_the_memory_was_used_does_not_empty_what_this_process_seeded(tmp_path: Path) -> None:
    """Kills: a load of a never-initialised store that deletes the documents the new process indexed."""
    manifest = _manifest()
    manager = _manager(tmp_path)
    instance, _plugin = _embedded()
    path = _save(manager, _managed(manager, instance, manifest))  # the plugin never ran: no store existed

    manager2 = _manager(tmp_path)
    instance2, plugin2 = _embedded()
    reborn = _managed(manager2, instance2, manifest)
    plugin2.index_document("seed", "the seeded token is beta")
    manager2.restore_checkpoint(reborn, path, manifest_content=manifest)
    assert any("beta" in str(row.get("text") or "") for row in plugin2.search("seeded"))


def test_a_backtrack_keeps_group_messages_that_arrived_after_the_checkpoint(tmp_path: Path) -> None:
    """Kills: an inbox put back to its checkpoint, which drops a message nobody read."""
    manifest = _manifest()
    resolved = _group_infra()
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    session = _managed(manager, instance, manifest)
    chains = open_single_agent_chains(instance, AGENT, resolved, manifest=manifest)
    try:
        (handle,) = chains.values()
        peer = _link_of(handle, "peer")
        peer.create_channel("room", members=[AGENT])
        _save(manager, session)
        peer.publish("room", "arrived after the checkpoint")
        session.backtrack(manager.checkpoint_store, steps=1)
        item = _inbox_item(chains, AGENT)
        assert item is not None and item.envelope is not None and "arrived after the checkpoint" in item.envelope.body
    finally:
        chains.close()


def test_a_backtrack_does_not_deliver_a_group_message_twice(tmp_path: Path) -> None:
    """Kills: an inbox put back to its checkpoint, which hands a consumed message over again."""
    manifest = _manifest()
    resolved = _group_infra()
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    session = _managed(manager, instance, manifest)
    chains = open_single_agent_chains(instance, AGENT, resolved, manifest=manifest)
    try:
        (handle,) = chains.values()
        peer = _link_of(handle, "peer")
        peer.create_channel("room", members=[AGENT])
        peer.publish("room", "m1")
        _save(manager, session)
        assert _inbox_item(chains, AGENT) is not None
        session.backtrack(manager.checkpoint_store, steps=1)
        assert _inbox_item(chains, AGENT) is None
    finally:
        chains.close()


# --- identity permits are process-local ---------------------------------------------------------------------------


def test_a_permit_forged_into_a_checkpoint_file_grants_nothing(tmp_path: Path) -> None:
    """Kills: a hand-edited checkpoint file that lets identity_revoke run for a call no guard allowed."""
    manifest = _manifest()
    manager = _manager(tmp_path)
    session = _managed(manager, _boot(tmp_path, manifest), manifest)
    path = _save(manager, session)
    blob = json.loads(path.read_text())
    blob["maps"]["permits"] = {
        "rows": [{"scope": "", "agent": AGENT, "tool": "identity_revoke", "call": "1", "issued_at": time.time()}]
    }
    path.write_text(json.dumps(blob))
    loaded = _load(tmp_path, manifest, path)
    assert not permits.take("", AGENT, "identity_revoke", "1", store=store_of(loaded.instance.kernel.config.state))


def test_a_permit_already_used_stays_used_after_an_in_process_backtrack(tmp_path: Path) -> None:
    """Kills: a backtrack that gives a spent permit back."""
    manifest = _manifest()
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    session = _managed(manager, instance, manifest)
    store = store_of(instance.kernel.config.state)
    permits.grant("", AGENT, "identity_revoke", "7", store=store)
    _save(manager, session)
    assert permits.take("", AGENT, "identity_revoke", "7", store=store)
    session.backtrack(manager.checkpoint_store, steps=1)
    assert not permits.take("", AGENT, "identity_revoke", "7", store=store_of(instance.kernel.config.state))


# --- a payload that does not decode changes nothing ----------------------------------------------------------------


class _Llm:
    kind = "openai"

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        return {"role": "assistant", "content": "ok", "finish_reason": "stop"}


def test_a_corrupt_map_refuses_the_load_before_the_kernel_changes(tmp_path: Path) -> None:
    manifest = _skill_manifest(tmp_path)
    manager = _manager(tmp_path)
    instance = _boot(tmp_path, manifest)
    instance.driver.engine.llm_provider = _Llm()
    session = _managed(manager, instance, manifest)
    instance.run_user_text("hello")  # the kernel of the checkpoint is not the kernel of a new agent
    _activate(instance)
    path = _save(manager, session)
    payload = json.loads(path.read_text())
    payload["maps"][f"{AGENT}/skills"] = {"activated": [1, 2]}
    path.write_text(json.dumps(payload))

    manager2 = _manager(tmp_path)
    fresh = _boot(tmp_path, manifest)
    target = _managed(manager2, fresh, manifest)
    before = fresh.snapshot()
    assert before != instance.snapshot()
    with pytest.raises(StateCodecError, match=r"activated"):
        manager2.restore_checkpoint(target, path, manifest_content=manifest)
    assert fresh.snapshot() == before
    assert not fresh.driver.ctx.handles.skill_session_state.is_activated("code-review")
