#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Loading a checkpoint through the real ``SessionManager`` restore path: JSON on disk,
a real driver context filled from the manifest, a real state registry."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.ctl.adapters.checkpoint import JsonCheckpointStore
from mas.ctl.session.manager import SessionManager
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.schema.egress import RequestCtxAssembly
from mas.runtime.session import ManifestRef, Session
from mas.runtime.state import PluginState, StateCodecError, state_field


@dataclass
class _Toy(PluginState):
    n: int = state_field(0)
    total: int = state_field(0, cumulative=True)
    high: int = state_field(0, merge="max")


class _Controller:
    def __init__(self) -> None:
        self._turn = 0
        self.agent_id = "agent"

    def restore_turn(self, turn: int) -> None:
        self._turn = turn


def _manifest(prompt: str) -> dict[str, Any]:
    return {"name": "agent", "spec": {"prompt": prompt}}


def _factory(manifest: dict[str, Any], session_id: str) -> tuple[RuntimeInstance, _Controller]:  # noqa: ARG001
    ctx = AutoCtxAssembler()
    ctx.injected_context.append(manifest["spec"]["prompt"])  # what the loader derives from the manifest
    ctx.capture_baseline()
    instance = RuntimeInstance.from_parts(ctx=ctx, enable_observability=False)
    instance.kernel.config.state.declare("toy", _Toy(n=3), owner="test", kind="governance")
    return instance, _Controller()


def _manager(tmp_path: Path) -> SessionManager:
    return SessionManager(checkpoint_store=JsonCheckpointStore(tmp_path), session_factory=_factory)


def _ctx(session: Session) -> AutoCtxAssembler:
    ctx = session.instance.driver.ctx
    assert isinstance(ctx, AutoCtxAssembler)
    return ctx


def _checkpoint(tmp_path: Path, manager: SessionManager) -> tuple[Path, dict[str, Any]]:
    instance, controller = _factory(_manifest("old prompt"), "s1")
    session = manager.create(instance, controller, _manifest("old prompt"), session_id="s1")
    ctx = _ctx(session)
    ctx.complete(RequestCtxAssembly(collect_id="1", operator_context="steer: be brief"))
    ctx.turn_index = 4
    toy = session.instance.kernel.config.state.owned("toy")
    toy.n, toy.total, toy.high = 7, 5, 2
    path = session.checkpoint(manager.checkpoint_store, label="c")
    manager.sessions.clear()
    return path, json.loads(path.read_text())


def test_old_checkpoint_without_maps_keeps_what_the_loader_built(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    path, payload = _checkpoint(tmp_path, manager)
    del payload["maps"]
    path.write_text(json.dumps(payload))
    forked = manager.fork_from_checkpoint(path, new_session_id="child")
    assert _ctx(forked).injected_context == ["old prompt"]
    assert forked.instance.kernel.config.state.owned("toy").n == 3  # the owner's initial state, not the default


def test_resume_with_an_edited_manifest_gets_the_new_prompt_and_keeps_the_steer(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    path, payload = _checkpoint(tmp_path, manager)
    edited = _manifest("new prompt")  # the manifest embedded in the file is edited (hash updated) before the resume
    payload["manifest"] = {"content": edited, "content_hash": ManifestRef.from_content(edited).content_hash}
    path.write_text(json.dumps(payload))
    forked = manager.fork_from_checkpoint(path, new_session_id="child")
    ctx = _ctx(forked)
    assert ctx.injected_context == ["new prompt", "steer: be brief"]
    assert ctx.turn_index == 4
    assert forked.instance.kernel.config.state.owned("toy").n == 7


def test_a_corrupt_map_refuses_the_load_and_registers_no_session(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    path, payload = _checkpoint(tmp_path, manager)
    payload["maps"]["toy"] = {"n": [1, 2]}
    path.write_text(json.dumps(payload))
    with pytest.raises(StateCodecError, match=r"map 'toy': n"):
        manager.fork_from_checkpoint(path, new_session_id="child")
    assert manager.sessions == {}


def test_the_instance_built_for_a_refused_load_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = _manager(tmp_path)
    path, payload = _checkpoint(tmp_path, manager)
    payload["maps"]["toy"] = {"n": [1, 2]}
    path.write_text(json.dumps(payload))
    stopped: list[RuntimeInstance] = []
    monkeypatch.setattr(RuntimeInstance, "stop", lambda self: stopped.append(self))
    with pytest.raises(StateCodecError):
        manager.fork_from_checkpoint(path, new_session_id="child")
    assert len(stopped) == 1  # no orphan engine, connection or observer is left behind


def _live_session(manager: SessionManager) -> tuple[Session, _Toy]:
    """A session already running, whose toy map has its own history (as after some turns)."""
    instance, controller = _factory(_manifest("old prompt"), "live")
    session = manager.create(instance, controller, _manifest("old prompt"), session_id="live")
    toy = instance.kernel.config.state.owned("toy")
    toy.n, toy.total, toy.high = 1, 100, 9
    return session, toy


def test_loading_a_checkpoint_loads_cumulative_fields_and_applies_merge_rules(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    path, _ = _checkpoint(tmp_path, manager)
    session, toy = _live_session(manager)
    manager.restore_checkpoint(session, path, manifest_content=_manifest("old prompt"))
    assert toy.n == 7
    assert toy.total == 5  # a load takes the checkpoint's cumulative value (an in-process backtrack keeps the host's)
    assert toy.high == 9  # merge="max" keeps the larger of host and checkpoint


def test_the_maps_are_checked_before_the_kernel_is_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = _manager(tmp_path)
    path, payload = _checkpoint(tmp_path, manager)
    payload["maps"]["toy"] = {"n": [1, 2]}
    path.write_text(json.dumps(payload))
    session, toy = _live_session(manager)
    loaded: list[Any] = []
    monkeypatch.setattr(RuntimeInstance, "load_checkpoint", lambda self, data: loaded.append(data))
    with pytest.raises(StateCodecError, match=r"map 'toy': n"):
        manager.restore_checkpoint(session, path, manifest_content=_manifest("old prompt"))
    assert loaded == [] and toy.n == 1


def test_maps_that_fail_to_apply_after_the_kernel_loaded_say_so_and_change_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path)
    path, _ = _checkpoint(tmp_path, manager)
    session, toy = _live_session(manager)

    def boom(self: _Toy) -> None:  # noqa: ARG001
        raise ValueError("hook failed")

    monkeypatch.setattr(_Toy, "after_restore", boom)
    with pytest.raises(RuntimeError, match="kernel state was loaded but the plugin maps could not be applied") as err:
        manager.restore_checkpoint(session, path, manifest_content=_manifest("old prompt"))
    assert isinstance(err.value.__cause__, ValueError)
    assert (toy.n, toy.total, toy.high) == (1, 100, 9)
