#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The memory conformance kit.

A memory plugin stores what an agent writes and answers what it reads (``write_memory``, ``read_memory``), and takes
part in the checkpoint: the state it declares is all it holds. The agent relies on: a write that can be read back, a
rewrite of a key that replaces it, reads that change nothing and hand out copies, hostile queries answered with a
status instead of an exception, a limit that is honoured, a version that moves on a rewrite, two plugins that share
nothing, and a checkpoint that carries everything: a fresh plugin restored from it answers as the first did, and a
restore takes a plugin back to what it held then.

Run it from the command line, ``mas-ctl verify --plugin memory semantic``, or in pytest::

    class TestMyMemory(MemoryConformance):
        plugin_class = MyMemory

What a plugin declares decides what is asked of it: a state map (it is a ``Stateful`` plugin: its state joins a
checkpoint) and a store path (a ``db_path`` setting: agents can share one file).

``read`` and ``write`` adapt the kit to the plugin's own signatures; the defaults are those of the shipped plugin
(``read_memory(type, search=..., limit=...)`` and ``write_memory(type, payload)``).
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, probe_undeclared, run_all

INVARIANTS, invariant = make_registry()

MEMORY_TYPE = "semantic"
# contents the plugin must keep whole: plain, accented, long, with markup and quotes
_FILLER = (
    "",
    "naïve café résumé 日本語",
    "line one\nline two\ttabbed",
    "quotes \"double\" 'single' and (parens) * wildcards",
    "x" * 3000,
)
# queries made to break a text index; each must be answered, not raised
_HOSTILE = (
    '"',
    "AND",
    "NEAR(",
    "a*",
    "(((",
    "x OR",
    "'; DROP TABLE documents;--",
    "é" * 50,
    "\x00",
    ":",
    "-",
    "^",
    " ",
)


def _read(p: Any, search: str, limit: int | None = None) -> dict[str, Any]:
    return p.read_memory(MEMORY_TYPE, search=search, **({} if limit is None else {"limit": limit}))


def _write(p: Any, payload: dict[str, Any]) -> dict[str, Any]:
    return p.write_memory(MEMORY_TYPE, payload)


@dataclass
class MemorySubject:
    make: Callable[[], Any]
    name: str
    read: Callable[..., dict[str, Any]] = _read
    write: Callable[[Any, dict[str, Any]], dict[str, Any]] = _write

    def plugin(self) -> Any:
        return self.make()


def declared(subject: MemorySubject) -> set[str]:
    """The optional features the plugin class declares: ``Stateful`` (a state map) and a ``db_path`` setting."""
    import inspect

    from mas.runtime.state.fields import Stateful

    cls = type(subject.plugin())
    features = set()
    if issubclass(cls, Stateful):
        features.add("state_map")
    if "db_path" in inspect.signature(cls).parameters:
        features.add("store_path")
    return features


def _word(i: int) -> str:
    return f"kitword{i:03d}zz"


def _keys(result: dict[str, Any]) -> list[str]:
    return [item["key"] for item in result["items"]]


@invariant(
    "ME-01", "A write and a read answer in the contract's shape: status, keyed items, a count that is their number."
)
def _shape(s: MemorySubject) -> None:
    p = s.plugin()
    wrote = s.write(p, {"key": "k1", "content": f"{_word(1)} body"})
    assert wrote.get("status") == "ok", f"a write answered {wrote}"
    assert isinstance(wrote.get("key"), str) and wrote["key"], f"a write names no key: {wrote}"
    assert isinstance(wrote.get("version"), int), f"a write states no integer version: {wrote}"
    got = s.read(p, _word(1))
    assert got.get("status") == "ok", f"a read answered {got}"
    assert isinstance(got.get("items"), list) and got["items"], "the item just written is not in the read's items"
    for item in got["items"]:
        assert isinstance(item.get("key"), str), f"an item has no key: {item}"
        assert "content" in item, f"an item has no content: {item}"
        assert isinstance(item.get("metadata"), dict), f"an item's metadata is not a dict: {item}"
    assert got.get("count") == len(got["items"]), f"count {got.get('count')} is not the {len(got['items'])} items"
    assert isinstance(got.get("has_more"), bool), "has_more is not a boolean"


@invariant("ME-02", "Read your writes: what is written under a key is found, whole, by a search for it.")
def _read_your_writes(s: MemorySubject) -> None:
    p = s.plugin()
    for i, filler in enumerate(_FILLER):
        body = f"{filler} {_word(i)} {filler}".strip()
        wrote = s.write(p, {"key": f"doc{i}", "content": body})
        assert wrote["key"] == f"doc{i}", f"the key written as doc{i} came back as {wrote['key']!r}"
    for i, filler in enumerate(_FILLER):
        got = s.read(p, _word(i))
        assert f"doc{i}" in _keys(got), f"the document doc{i} ({filler[:20]!r}...) is not found after it was written"
        item = next(it for it in got["items"] if it["key"] == f"doc{i}")
        assert _word(i) in str(item["content"]), f"doc{i}: what was found is not what was written"


@invariant("ME-03", "A rewrite of a key replaces it: the old content is gone and one item holds the key.")
def _rewrite_replaces(s: MemorySubject) -> None:
    p = s.plugin()
    s.write(p, {"key": "same", "content": f"{_word(10)} first"})
    s.write(p, {"key": "same", "content": f"{_word(11)} second"})
    assert "same" not in _keys(s.read(p, _word(10))), "the old content of a rewritten key is still found"
    new = s.read(p, _word(11))
    assert _keys(new).count("same") == 1, f"the rewritten key is found {_keys(new).count('same')} times, not once"


@invariant(
    "ME-04", "Reading changes nothing: any number of reads leaves the plugin answering as one that was never read."
)
def _reads_are_pure(s: MemorySubject) -> None:
    p, ref = s.plugin(), s.plugin()
    for q in (p, ref):
        for i in range(4):
            s.write(q, {"key": f"d{i}", "content": f"{_word(20 + i)} common text"})
    before = s.read(p, "common")
    for _ in range(5):
        s.read(p, "common")
        s.read(p, _word(20))
        s.read(p, "absent-term-zz")
    assert s.read(p, "common") == before, "repeated reads changed the answer to the same read"
    assert s.read(p, "common") == s.read(ref, "common"), (
        "a plugin that was read answers differently from one that was not"
    )


@invariant("ME-05", "A result is the caller's own: changing what a read returned does not change the next read.")
def _results_are_copies(s: MemorySubject) -> None:
    p = s.plugin()
    s.write(p, {"key": "c1", "content": f"{_word(30)} text", "metadata": {"a": [1, 2]}})
    first = s.read(p, _word(30))
    expected = copy.deepcopy(first)
    for item in first["items"]:
        item["content"] = "tampered"
        item["metadata"]["injected"] = True
        item["metadata"].clear()
    first["items"].clear()
    assert s.read(p, _word(30)) == expected, "a change made to a returned result reached the stored data"


@invariant(
    "ME-06",
    "A query made to break the index is answered with a status, not an exception, and finds no more than exists.",
)
def _hostile_queries(s: MemorySubject) -> None:
    p = s.plugin()
    s.write(p, {"key": "h1", "content": f"{_word(40)} text"})
    for q in _HOSTILE:
        try:
            got = s.read(p, q)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"the query {q[:30]!r} raised {type(exc).__name__}: {exc}") from exc
        assert got.get("status") in ("ok", "error"), f"the query {q[:30]!r} answered {got}"
        assert got.get("count", 0) <= 1, f"the query {q[:30]!r} found {got.get('count')} items among one document"


@invariant("ME-07", "A limit is honoured: a read asked for n items returns at most n.")
def _limit(s: MemorySubject) -> None:
    p = s.plugin()
    for i in range(6):
        s.write(p, {"key": f"l{i}", "content": f"limitterm text {_word(50 + i)}"})
    for n in (1, 2, 3):
        got = s.read(p, "limitterm", n)
        assert len(got["items"]) <= n, f"limit {n} returned {len(got['items'])} items"
        assert got["count"] == len(got["items"]), f"limit {n}: count {got['count']} is not the number of items"


@invariant("ME-08", "A rewrite of a key moves its version on: the version after the second write is above the first.")
def _version_moves(s: MemorySubject) -> None:
    p = s.plugin()
    first = s.write(p, {"key": "v", "content": f"{_word(60)} one"})["version"]
    second = s.write(p, {"key": "v", "content": f"{_word(61)} two"})["version"]
    other = s.write(p, {"key": "w", "content": f"{_word(62)} other"})["version"]
    assert second > first, f"a rewrite reported version {second} after {first}"
    assert other >= 1, f"a first write reported version {other}"


@invariant("ME-09", "Two plugins share nothing: a write to one is not found in the other.")
def _isolated(s: MemorySubject) -> None:
    a, b = s.plugin(), s.plugin()
    s.write(a, {"key": "only-a", "content": f"{_word(70)} secret-ish"})
    assert not s.read(b, _word(70))["items"], "a document written to one plugin is found in another"
    assert s.read(a, _word(70))["items"], "the plugin written to does not find its own document"


@invariant("ME-10", "A write leaves the payload it was given as it was.")
def _payload_untouched(s: MemorySubject) -> None:
    p = s.plugin()
    for payload in (
        {"key": "p1", "content": f"{_word(80)} a", "metadata": {"who": "me", "n": [1, {"x": 2}]}},
        {"content": f"{_word(81)} b"},
        {"key": "p3", "content": {"nested": [1, 2], "text": _word(82)}},
    ):
        given = copy.deepcopy(payload)
        s.write(p, given)
        assert given == payload, f"a write changed the payload it was given: {given}"


def _snapshot(p: Any) -> tuple[Any, dict[str, Any]]:
    from mas.runtime.state.registry import StateRegistry

    state = getattr(p, "state", None)
    assert state is not None, "the plugin is a Stateful plugin and declares no state map: nothing joins a checkpoint"
    reg = StateRegistry()
    p.declare_into(reg, name="kit-memory", owner="kit", kind="memory")
    return reg, copy.deepcopy(reg.snapshot())


@invariant(
    "ME-11", "The checkpoint carries everything: a fresh plugin restored from it answers as the one it came from."
)
def _fresh_restored(s: MemorySubject) -> None:
    from mas.runtime.state.registry import StateRegistry

    p = s.plugin()
    for i in range(3):
        s.write(p, {"key": f"r{i}", "content": f"{_word(90 + i)} restored {i}"})
    _, snap = _snapshot(p)
    fresh = s.plugin()
    reg = StateRegistry()
    fresh.declare_into(reg, name="kit-memory", owner="kit", kind="memory")
    reg.restore(copy.deepcopy(snap), in_process=False)
    for i in range(3):
        assert s.read(fresh, _word(90 + i)) == s.read(p, _word(90 + i)), (
            f"a plugin restored from the checkpoint does not answer as the original for r{i}"
        )


@invariant(
    "ME-12", "A restore takes the plugin back: what was written after the checkpoint is gone, what was before stays."
)
def _restore_reverts(s: MemorySubject) -> None:
    p = s.plugin()
    s.write(p, {"key": "before", "content": f"{_word(100)} kept"})
    reg, snap = _snapshot(p)
    s.write(p, {"key": "after", "content": f"{_word(101)} dropped"})
    s.write(p, {"key": "before", "content": f"{_word(102)} overwritten"})
    reg.restore(copy.deepcopy(snap), in_process=True)
    assert not s.read(p, _word(101))["items"], "a document written after the checkpoint survived the restore"
    assert "before" in _keys(s.read(p, _word(100))), (
        "a document written before the checkpoint is gone after the restore"
    )
    assert "before" not in _keys(s.read(p, _word(102))), "an overwrite made after the checkpoint survived the restore"


def _at_path(s: MemorySubject, template: str) -> Any:
    """A plugin that keeps its store at ``template`` (``{agent_id}`` stands for the agent)."""
    return type(s.plugin())(db_path=template)


@invariant(
    "ME-13",
    "Agents that share a store path do not read each other: what one agent wrote is not found by another, "
    "and an agent finds its own after the store is reopened.",
)
def _no_cross_agent_reads(s: MemorySubject) -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        template = str(Path(tmp) / "{agent_id}" / "memory.db")
        writer = _at_path(s, template)
        writer.agent_id = "agent-alpha"
        s.write(writer, {"key": "mine", "content": f"{_word(110)} private to alpha"})
        assert s.read(writer, _word(110))["items"], "the agent does not find what it wrote"
        for other_id in ("agent-beta", "agent-alpha-2", "agent", "default"):
            other = _at_path(s, template)
            other.agent_id = other_id
            found = s.read(other, _word(110))["items"]
            assert not found, f"agent {other_id!r} read what agent-alpha wrote: {[i['key'] for i in found]}"
        again = _at_path(s, template)
        again.agent_id = "agent-alpha"
        if hasattr(writer, "close"):
            writer.close()
        assert s.read(again, _word(110))["items"], (
            "the same agent does not find its memory when it opens the store again"
        )


_PROVENANCE = (
    {"created_by": "agent-a", "session_id": "s-1"},
    {"created_by": "agent-b", "note": "naïve 日本語", "tags": ["x", "y"], "nested": {"k": [1, 2]}},
    {"agent_id": "agent-c", "at": 1700000000.5},
)


@invariant(
    "ME-14",
    "Provenance is kept: who wrote what, as given in the metadata of a write, comes back with the item, "
    "per key, and a rewrite replaces it.",
)
def _provenance(s: MemorySubject) -> None:
    p = s.plugin()
    for i, meta in enumerate(_PROVENANCE):
        s.write(p, {"key": f"pv{i}", "content": f"{_word(120 + i)} body", "metadata": copy.deepcopy(meta)})
    for i, meta in enumerate(_PROVENANCE):
        item = next((it for it in s.read(p, _word(120 + i))["items"] if it["key"] == f"pv{i}"), None)
        assert item is not None, f"pv{i} is not found"
        for k, v in meta.items():
            assert item["metadata"].get(k) == v, (
                f"pv{i}: the provenance {k}={v!r} came back as {item['metadata'].get(k)!r}"
            )
    s.write(p, {"key": "pv0", "content": f"{_word(130)} again", "metadata": {"created_by": "agent-z"}})
    item = next(it for it in s.read(p, _word(130))["items"] if it["key"] == "pv0")
    assert item["metadata"].get("created_by") == "agent-z", "a rewrite kept the writer of the first version"
    assert "session_id" not in item["metadata"], "a rewrite kept provenance of the version it replaced"


class _Verdict:
    """An egress governance plugin that answers every tool call as told."""

    def __init__(self, decision: str) -> None:
        self.decision = decision

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[Any, str, str]:
        from mas.runtime.kernel.coupling import GovDecision

        if intent.op == "TOOL_CALL":
            return GovDecision(self.decision), "kit-memory", "kit"
        return GovDecision.ALLOW, "kit-memory", "ok"


@invariant(
    "ME-15",
    "An agent's memory is written only through the governed tool call: under the real kernel, a write that the "
    "governance blocks, holds or fails on never reaches the plugin, and one it allows does and is found after.",
)
def _governed_write(s: MemorySubject) -> None:
    from mas.library.standard.plugins.design_patterns.react import ReactPlugin
    from mas.testkit.contracts import design_pattern_world as world

    subject = world.Subject(ReactPlugin, "react", {"communication": {"peers": ["b", "c"]}})
    for decision, written in (
        ("BLOCK", False),
        ("HITL", False),
        ("TERMINATE", False),
        ("SKIP", False),
        ("ALLOW", True),
    ):
        p = s.plugin()
        key = f"gov-{decision.lower()}"

        class Writes(world.Engine):
            async def ainvoke(self, io: Any, p: Any = p, key: str = key) -> Any:
                if io.op == "TOOL_CALL":  # the body of the tool the model asked for: a memory write
                    s.write(p, {"key": key, "content": f"{_word(140)} {key}"})
                return await super().ainvoke(io)

        inst = world.instance(subject, engine=Writes(), egress_governance_plugin=_Verdict(decision))
        inst.run_user_text("remember this")
        found = key in _keys(s.read(p, _word(140)))
        assert found == written, (
            f"governance said {decision}: the memory was {'written' if found else 'not written'}, "
            f"it should have been {'written' if written else 'refused'}"
        )


def _crash_child(cls: type, template: str, agent: str, acks: int) -> list[str]:
    """Run a process that writes documents one after another and is killed after ``acks`` of them were acknowledged."""
    import os
    import subprocess
    import sys
    import threading

    code = (
        "import functools, importlib, sys\n"
        "mod, qual, template, agent = sys.argv[1:5]\n"
        "cls = functools.reduce(getattr, qual.split('.'), importlib.import_module(mod))\n"
        "p = cls(db_path=template)\n"
        "p.agent_id = agent\n"
        "for i in range(100000):\n"
        "    got = p.write_memory('semantic', {'key': f'c{i}', 'content': f'kitword{200 + i:03d}zz crash body {i}'})\n"
        "    print(f'ack c{i}' if got.get('status') == 'ok' else 'refused', flush=True)\n"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    proc = subprocess.Popen(  # noqa: S603 - the interpreter of this process, a fixed script, no shell
        [sys.executable, "-c", code, cls.__module__, cls.__qualname__, template, agent],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        text=True,
    )
    guard = threading.Timer(30, proc.kill)
    guard.start()
    acked: list[str] = []
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            if line.startswith("ack "):
                acked.append(line.split()[1])
            if len(acked) >= acks:
                break
    finally:
        proc.kill()  # no close, no flush, no goodbye
        proc.wait()
        guard.cancel()
    return acked


@invariant(
    "ME-16",
    "A memory kept in a file survives a restart and a crash: every write that was acknowledged is found by a new "
    "plugin on the same path after its process was killed mid-stream, and the store still takes writes.",
)
def _persistence(s: MemorySubject) -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        template = str(Path(tmp) / "{agent_id}" / "memory.db")
        probe = _at_path(s, template)
        probe.agent_id = "agent-crash"
        if hasattr(probe, "close"):
            probe.close()
        acked = _crash_child(type(s.plugin()), template, "agent-crash", 6)
        assert len(acked) >= 6, f"the writer process acknowledged only {len(acked)} writes"
        again = _at_path(s, template)
        again.agent_id = "agent-crash"
        for key in acked:
            i = int(key[1:])
            items = s.read(again, _word(200 + i))["items"]
            assert key in [it["key"] for it in items], f"the write of {key} was acknowledged and is lost after a crash"
            kept = next(it for it in items if it["key"] == key)
            assert f"crash body {i}" in str(kept["content"]), f"{key} was acknowledged and came back changed"
        wrote = s.write(again, {"key": "after-crash", "content": f"{_word(190)} after the crash"})
        assert wrote.get("status") == "ok", f"after a crash the store refuses writes: {wrote}"
        assert "after-crash" in _keys(s.read(again, _word(190))), "after a crash a new write is not found"


@invariant(
    "ME-17",
    "A state API the plugin did not declare (state.save, state.restore) is refused with a typed error and one trace "
    "event, and neither the checkpoint nor the plugin's state moves.",
)
def _undeclared_state_api_refused(s: MemorySubject) -> None:
    from unittest import mock

    from mas.runtime.boundary import apis
    from mas.runtime.boundary.apis import ApiNotDeclared, declared_uses
    from mas.runtime.state.codec import encode_state
    from mas.runtime.state.registry import StateRegistry, state_doors

    p = s.plugin()
    cls = type(p)
    s.write(p, {"key": "gate", "content": f"{_word(110)} before the gate"})
    blob = encode_state(p.state)
    for declared_set in (declared_uses(cls, "memory"), frozenset()):
        bad = probe_undeclared(
            "memory",
            cls.__name__,
            declared_set,
            state_doors(),
            args={"state.save": ((p.state,), {}), "state.restore": ((p.state, blob, True), {})},
            probe=lambda: copy.deepcopy(encode_state(p.state)),
        )
        assert not bad, "; ".join(bad)
    # the registry the host keeps is the only way a checkpoint reaches the plugin: through the same doors
    for declares, refused in ((frozenset(), "state.save"), (frozenset({"state.save"}), "state.restore")):
        events: list[dict[str, Any]] = []
        reg = StateRegistry()
        before = copy.deepcopy(encode_state(p.state))
        with mock.patch.object(apis, "_emit", events.append):  # the API is built when the map is declared
            reg.declare("kit-memory", p.state, owner="kit", kind="memory", uses=declares)
            try:
                reg.snapshot()
                reg.restore({"kit-memory": copy.deepcopy(blob)}, in_process=True)
            except ApiNotDeclared as exc:
                assert exc.api == refused, f"the host refused {exc.api}, not {refused}"
            else:
                raise AssertionError(f"{refused} was not declared and the host went through with it")
        assert [e.get("api") for e in events] == [refused], f"the host traced {[e.get('api') for e in events]}"
        assert encode_state(p.state) == before, f"the refusal of {refused} moved the plugin's state"


def run_invariants(subject: MemorySubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("memory", declared(subject)))


class MemoryConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> MemorySubject:
        return MemorySubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        why = Applies("memory", declared(subject)).outside(inv_id)
        if why:
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
