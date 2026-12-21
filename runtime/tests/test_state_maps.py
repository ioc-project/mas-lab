#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kernel-owned state maps: codec, field rules, checkpoint wiring."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.session import ManifestRef, Session, SessionLineage
from mas.runtime.session.snapshot import SnapshotRef
from mas.runtime.state import (
    PERMITS_MAP,
    PluginState,
    StateCodecError,
    Stateful,
    StateRegistry,
    UnsupportedStateTypeError,
    plugin_map_name,
    state_field,
)
from mas.runtime.state.codec import encode_state, restore_state


@dataclass
class Inner:
    x: int = 0
    y: str = ""


@dataclass
class RoundTripState(PluginState):
    n: int = state_field(0)
    flag: bool = state_field(False)
    label: str = state_field("")
    ratio: float = state_field(0.0)
    missing: str | None = state_field(None)
    items: list[int] = state_field(default_factory=list)
    tags: set[str] = state_field(default_factory=set)
    frozen: frozenset[str] = state_field(default_factory=frozenset)
    pair: tuple[str, int] = state_field(default_factory=lambda: ("a", 0))
    named: dict[str, int] = state_field(default_factory=dict)
    keyed: dict[tuple[str, str], int] = state_field(default_factory=dict)
    nested: Inner = state_field(default_factory=Inner)


@dataclass
class Counter(PluginState):
    n: int = state_field(0)
    total: int = state_field(0, cumulative=True)

    def allow(self) -> bool:
        return self.n < 2


@dataclass
class Merged(PluginState):
    seen: set[str] = state_field(default_factory=set, merge="union")
    high: int = state_field(0, merge="max")


@dataclass
class NestedWithHandle(PluginState):
    n: int = state_field(0)
    handle: list[int] = field(default_factory=list)


@dataclass
class OuterWithHandle(PluginState):
    inner: NestedWithHandle = state_field(default_factory=NestedWithHandle)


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


def test_round_trip_of_every_supported_type() -> None:
    src = RoundTripState(
        n=3,
        flag=True,
        label="ok",
        ratio=1.5,
        missing=None,
        items=[1, 2],
        tags={"b", "a"},
        frozen=frozenset({"z"}),
        pair=("k", 9),
        named={"q": 1},
        keyed={("agent", "LLM_CALL"): 4},
        nested=Inner(x=7, y="in"),
    )
    registry = StateRegistry()
    registry.declare("toy", src, owner="test", kind="governance")
    blob = registry.snapshot()
    dst = RoundTripState()
    other = StateRegistry()
    other.declare("toy", dst, owner="test", kind="governance")
    other.restore(blob, in_process=False)
    assert dst.n == 3 and dst.flag is True and dst.label == "ok"
    assert dst.ratio == 1.5 and dst.missing is None
    assert dst.items == [1, 2]
    assert dst.tags == {"a", "b"}
    assert dst.frozen == frozenset({"z"})
    assert dst.pair == ("k", 9)
    assert dst.named == {"q": 1}
    assert dst.keyed == {("agent", "LLM_CALL"): 4}
    assert dst.nested == Inner(x=7, y="in")


def test_collection_restore_keeps_the_live_object() -> None:
    src = RoundTripState(tags={"a"}, named={"k": 1}, items=[1])
    tags, named, items = src.tags, src.named, src.items
    registry = StateRegistry()
    registry.declare("toy", src, owner="test", kind="governance")
    blob = registry.snapshot()
    src.tags.add("b")
    src.named["k"] = 9
    src.items.append(2)
    registry.restore(blob, in_process=False)
    assert src.tags is tags and src.named is named and src.items is items
    assert src.tags == {"a"} and src.named == {"k": 1} and src.items == [1]


def test_cumulative_kept_on_in_process_backtrack_and_restored_on_load() -> None:
    live = Counter(n=1, total=4)
    registry = StateRegistry()
    registry.declare("c", live, owner="test", kind="governance")
    blob = registry.snapshot()
    live.n = 8
    live.total = 10
    registry.restore(blob, in_process=True)
    assert live.n == 1 and live.total == 10
    fresh = Counter()
    loaded = StateRegistry()
    loaded.declare("c", fresh, owner="test", kind="governance")
    loaded.restore(blob, in_process=False)
    assert fresh.n == 1 and fresh.total == 4


def test_unsupported_type_raises_with_the_field_name() -> None:
    @dataclass
    class Bad(PluginState):
        blob: bytes = state_field(b"")

    with pytest.raises(UnsupportedStateTypeError, match="Bad.blob"):
        StateRegistry().declare("bad", Bad(), owner="test", kind="governance")


def test_checkpoint_without_maps_restores_nothing() -> None:
    live = Counter(n=3, total=3)
    registry = StateRegistry()
    registry.declare("c", live, owner="test", kind="governance")
    registry.restore(None, in_process=False)
    registry.restore({}, in_process=False)
    assert live.n == 3 and live.total == 3


def test_unknown_owner_is_ignored(caplog: pytest.LogCaptureFixture) -> None:
    registry = StateRegistry()
    registry.restore({"ghost": {"n": 1}}, in_process=False)
    assert "ghost" in caplog.text
    registry.restore({"ghost": {"n": 2}}, in_process=False)
    assert caplog.text.count("ghost") == 1
    registry.restore({}, in_process=True)
    assert registry.snapshot()["ghost"] == {"n": 2}  # a later restore does not drop the blob


def test_merge_union_and_max_on_load() -> None:
    host = Merged(seen={"a", "b"}, high=5)
    registry = StateRegistry()
    registry.declare("m", host, owner="test", kind="governance")
    blob = {"m": {"seen": {"$set": ["b", "c"]}, "high": 3}}
    registry.restore(blob, in_process=False)
    assert host.seen == {"a", "b", "c"}
    assert host.high == 5


def test_view_is_read_only() -> None:
    live = Counter(n=1)
    registry = StateRegistry()
    registry.declare("c", live, owner="test", kind="governance")
    view = registry.view("c")
    assert view.n == 1
    with pytest.raises(AttributeError, match="read-only"):
        view.n = 9
    live.n = 2
    assert view.n == 2
    with pytest.raises(AttributeError, match="no field"):
        view.allow()


def test_view_does_not_expose_a_writable_collection() -> None:
    live = RoundTripState(named={"k": 1}, tags={"a"}, items=[1])
    registry = StateRegistry()
    registry.declare("toy", live, owner="test", kind="governance")
    view = registry.view("toy")
    with pytest.raises(TypeError):
        view.named["k"] = 9
    with pytest.raises(AttributeError):
        view.tags.add("b")
    with pytest.raises(AttributeError):
        view.items.append(2)
    assert live.named == {"k": 1} and live.tags == {"a"} and live.items == [1]


def test_restore_does_not_clobber_a_plain_field() -> None:
    live = OuterWithHandle()
    live.inner.n = 1
    live.inner.handle.append(9)
    handle = live.inner.handle
    restore_state(live, encode_state(OuterWithHandle(inner=NestedWithHandle(n=4))), in_process=False)
    assert live.inner.n == 4
    assert live.inner.handle is handle and live.inner.handle == [9]


def test_two_instances_of_one_plugin_need_their_own_map_name() -> None:
    @dataclass
    class Box(PluginState):
        n: int = state_field(0)

    class Owner(Stateful):
        plugin_id = "box"

        def __init__(self) -> None:
            self.state = Box()

    first, second = Owner(), Owner()
    registry = StateRegistry()
    first.declare_into(registry, agent_id="desk", kind="governance")
    first.declare_into(registry, agent_id="desk", kind="governance")  # same object: idempotent
    with pytest.raises(ValueError, match="already declared by 'Owner\\(box\\)'"):
        second.declare_into(registry, agent_id="desk", kind="governance")
    second.declare_into(registry, agent_id="desk", instance="b", kind="governance")
    first.state.n, second.state.n = 3, 4
    assert registry.owned(plugin_map_name("box", agent_id="desk")).n == 3
    assert registry.owned(plugin_map_name("box", agent_id="desk", instance="b")).n == 4


def test_two_kernel_configs_do_not_share_permits() -> None:
    first, second = KernelConfig(), KernelConfig()
    assert first.state.owned(PERMITS_MAP) is not second.state.owned(PERMITS_MAP)


def test_plugin_map_name() -> None:
    assert plugin_map_name("budget@v1", agent_id="desk") == "desk/budget@v1"
    assert plugin_map_name("budget@v1") == "budget@v1"
    assert plugin_map_name("identity", agent_id="desk", instance="0") == "desk/identity/0"


def test_snapshot_digest_unchanged_when_maps_are_empty_or_kernel_only() -> None:
    empty = SnapshotRef.from_state(session_id="s", parent_snapshot_id=None, turn=1)
    omitted = SnapshotRef.from_state(session_id="s", parent_snapshot_id=None, turn=1, maps={})
    assert empty.state_digest == omitted.state_digest
    plugin = SnapshotRef.from_state(session_id="s", parent_snapshot_id=None, turn=1, maps={"desk/toy": {"n": 1}})
    assert plugin.state_digest != empty.state_digest


def test_load_restore_changes_a_later_decision() -> None:
    live = Counter(n=1, total=1)
    registry = StateRegistry()
    registry.declare("c", live, owner="test", kind="governance")
    blob = registry.snapshot()
    live.n = 2
    live.total = 2
    assert not live.allow()
    fresh = Counter()
    loaded = StateRegistry()
    loaded.declare("c", fresh, owner="test", kind="governance")
    loaded.restore(blob, in_process=False)
    assert fresh.allow()
    fresh.n += 1
    assert not fresh.allow()


def test_session_digest_ignores_kernel_maps() -> None:
    def _kernel_session(counter: Counter) -> Session:
        config = KernelConfig()
        config.state.declare("kernel-toy", counter, owner="kernel")
        instance = RuntimeInstance.from_parts(config=config, enable_observability=False)
        return Session(
            session_id="s1",
            instance=instance,
            controller=type("C", (), {"_turn": 0, "agent_id": "agent", "restore_turn": lambda self, t: None})(),
            working_memory=WorkingMemoryRegistry(),
            lineage=SessionLineage(session_id="s1"),
            manifest_ref=ManifestRef.from_content({"name": "agent", "spec": {}}),
        )

    empty = _kernel_session(Counter())
    filled = _kernel_session(Counter(n=3, total=3))
    empty_snap = empty.take_snapshot(label="e")
    filled_snap = filled.take_snapshot(label="f")
    assert empty_snap.ref.state_digest == filled_snap.ref.state_digest
    assert empty_snap.maps["kernel-toy"]["n"] == 0
    assert filled_snap.maps["kernel-toy"]["n"] == 3


def _session(counter: Counter) -> tuple[Session, Counter]:
    config = KernelConfig()
    config.state.declare("c", counter, owner="test", kind="governance")
    instance = RuntimeInstance.from_parts(config=config, enable_observability=False)
    session = Session(
        session_id="s1",
        instance=instance,
        controller=type("C", (), {"_turn": 0, "agent_id": "agent", "restore_turn": lambda self, t: None})(),
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="s1"),
        manifest_ref=ManifestRef.from_content({"name": "agent", "spec": {}}),
    )
    return session, counter


def test_session_checkpoint_writes_maps_at_their_defaults_and_restores_on_backtrack() -> None:
    session, counter = _session(Counter())
    store = _Store()
    session.checkpoint(store, label="empty")
    assert store.payload is not None
    assert store.payload["maps"]["c"] == {"n": 0, "total": 0}
    counter.n = 1
    counter.total = 4
    session.checkpoint(store, label="used")
    assert store.payload["maps"]["c"]["n"] == 1
    counter.n = 8
    session.backtrack(store, steps=1)
    assert counter.n == 1 and counter.total == 4


def test_kind_must_be_listed() -> None:
    with pytest.raises(ValueError, match="STATEFUL_KINDS"):
        StateRegistry().declare("x", Counter(), owner="t", kind="eval_metric")


# --- review round: atomic restore, pending blobs, aliasing, digest ---------------------------


@dataclass
class Hooked(PluginState):
    n: int = state_field(0)
    seen: list[int] = field(default_factory=list)  # not state: derived by after_restore
    fail: bool = field(default=False)
    peer: Any = field(default=None)

    def after_restore(self) -> None:
        if self.fail:
            raise RuntimeError("boom")
        if self.peer is not None:
            self.seen.append(self.peer.n)


def _hooked_pair() -> tuple[StateRegistry, Hooked, Hooked]:
    first, second = Hooked(n=1), Hooked(n=2)
    first.peer = second
    registry = StateRegistry()
    registry.declare("a", first, owner="t", kind="governance")
    registry.declare("b", second, owner="t", kind="governance")
    return registry, first, second


def test_every_after_restore_runs_after_every_map_is_applied() -> None:
    registry, first, second = _hooked_pair()
    registry.restore({"a": {"n": 10}, "b": {"n": 20}}, in_process=False)
    assert first.seen == [20]  # a hook never sees a later map still old


def test_a_raising_after_restore_puts_every_map_back_and_names_the_map() -> None:
    registry, first, second = _hooked_pair()
    second.fail = True
    with pytest.raises(RuntimeError, match="boom") as err:
        registry.restore({"a": {"n": 10}, "b": {"n": 20}}, in_process=False)
    assert first.n == 1 and second.n == 2
    assert any("map 'b'" in note for note in err.value.__notes__)


def test_a_blob_with_no_owner_remembers_how_it_was_loaded() -> None:
    registry = StateRegistry()
    registry.restore({"first": {"n": 1, "total": 5}}, in_process=True)
    registry.restore({"second": {"n": 2, "total": 7}}, in_process=False)
    backtracked, loaded = Counter(total=100), Counter(total=100)
    registry.declare("first", backtracked, owner="t", kind="governance")
    registry.declare("second", loaded, owner="t", kind="governance")
    assert (backtracked.n, backtracked.total) == (1, 100)  # cumulative kept on an in-process restore
    assert (loaded.n, loaded.total) == (2, 7)  # and loaded on a load


def test_a_blob_that_does_not_decode_at_declaration_leaves_the_registry_as_it_was() -> None:
    registry = StateRegistry()
    registry.restore({"x": {"n": [1]}}, in_process=False)
    owner = Counter(n=3)
    with pytest.raises(StateCodecError, match=r"map 'x': n"):
        registry.declare("x", owner, owner="t", kind="governance")
    assert not registry.has("x") and owner.n == 3
    assert registry.snapshot()["x"] == {"n": [1]}


def test_an_after_restore_that_raises_at_declaration_leaves_the_registry_as_it_was() -> None:
    registry = StateRegistry()
    registry.restore({"h": {"n": 5}}, in_process=False)
    broken = Hooked(n=1, fail=True)
    with pytest.raises(RuntimeError, match="boom"):
        registry.declare("h", broken, owner="t", kind="governance")
    assert not registry.has("h") and broken.n == 1
    registry.declare("h", Hooked(n=1), owner="t", kind="governance")  # the blob was kept
    assert registry.owned("h").n == 5


@pytest.mark.parametrize("blob", [[1], "garbage", {1: 2}])
def test_a_blob_with_no_owner_is_checked_up_front(blob: Any) -> None:
    registry = StateRegistry()
    with pytest.raises(StateCodecError, match="map 'ghost'"):
        registry.restore({"ghost": blob}, in_process=False)
    assert "ghost" not in registry.snapshot()


def test_a_blob_with_no_owner_is_a_copy_in_and_out() -> None:
    registry = StateRegistry()
    payload = {"ghost": {"n": 1}}
    registry.restore(payload, in_process=False)
    payload["ghost"]["n"] = 99
    out = registry.snapshot()
    assert out["ghost"] == {"n": 1}
    out["ghost"]["n"] = 5
    assert registry.snapshot()["ghost"] == {"n": 1}


def test_the_digest_input_holds_a_filled_plugin_map_and_not_an_empty_or_kernel_one() -> None:
    registry = StateRegistry()
    registry.declare("filled", Counter(n=2), owner="t", kind="governance")
    registry.declare("empty", Counter(), owner="t", kind="governance")
    registry.declare("kernel-filled", Counter(n=4), owner="kernel")
    full, digest = registry.snapshot_and_digest()
    assert set(full) == {"filled", "empty", "kernel-filled"}
    assert set(digest) == {"filled"}


def _hooked_session() -> tuple[Session, Hooked, Counter, list[int]]:
    config = KernelConfig()
    counter, hooked = Counter(), Hooked()
    config.state.declare("c", counter, owner="test", kind="governance")
    config.state.declare("h", hooked, owner="test", kind="governance")
    turns: list[int] = []
    controller = type(
        "C",
        (),
        {"_turn": 0, "agent_id": "agent", "restore_turn": lambda self, t: turns.append(t)},  # noqa: ARG005
    )()
    session = Session(
        session_id="s1",
        instance=RuntimeInstance.from_parts(config=config, enable_observability=False),
        controller=controller,
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="s1"),
        manifest_ref=ManifestRef.from_content({"name": "agent", "spec": {}}),
    )
    return session, hooked, counter, turns


def test_a_backtrack_whose_maps_fail_changes_nothing() -> None:
    session, hooked, counter, turns = _hooked_session()
    store = _Store()
    session.checkpoint(store, label="one")
    counter.n, hooked.n, hooked.fail = 8, 9, True
    with pytest.raises(RuntimeError, match="boom"):
        session.backtrack(store, steps=1)
    assert counter.n == 8 and hooked.n == 9 and turns == []


def test_restoring_a_snapshot_whose_maps_fail_changes_nothing() -> None:
    session, hooked, counter, turns = _hooked_session()
    snap = session.take_snapshot(label="one")
    counter.n, hooked.n, hooked.fail = 8, 9, True
    with pytest.raises(RuntimeError, match="boom"):
        session.restore_snapshot(snap)
    assert counter.n == 8 and hooked.n == 9 and turns == []  # the turn was not rewound either


def test_a_session_snapshot_encodes_each_map_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime.state import registry as registry_module

    session, _, _, _ = _hooked_session()
    calls: list[Any] = []
    real = registry_module.encode_state
    monkeypatch.setattr(registry_module, "encode_state", lambda obj: calls.append(obj) or real(obj))
    snap = session.take_snapshot(label="one")
    assert len(calls) == len(snap.maps)
