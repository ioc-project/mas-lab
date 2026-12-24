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

Two more hooks let the kit break things the plugin cannot break by itself: ``failing(secret)`` builds a plugin whose
store fails every call (the service is down, the key is refused) and whose credential, if it has one, is ``secret``;
``sibling(plugin)`` builds a second plugin on the store the first one uses (the same file, the same space), and
``other_agent(plugin)`` one on that store for a different agent. A subject that gives a hook declares the feature, and
the invariant that needs it is asked (ME-18 and ME-19 need ``failing``, ME-21 and ME-31 a sibling, ME-32 and ME-33 an
other agent); a subject that gives none is not held to them, and ``mas-ctl verify`` lists them as outside its contract.
A memory kept in a file gets its sibling for free.

A search is judged by what it returns, not by whether it returns something: a store that ranks by similarity answers
every query with its nearest items, so "the old content is gone" means no item holds it.

Not asked of a memory: being safe to call from several threads of one instance. The memory host serializes the calls of
one memory; two instances on one store (two workers of a lab) do not wait for each other, and ME-21 holds them to it.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, ClassVar

from mas.testkit.contracts.base import (
    Kit,
    PluginConformance,
    make_registry,
    probe_undeclared,
)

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


def _delete(p: Any, key: str) -> dict[str, Any]:
    return p.delete_memory(MEMORY_TYPE, key)


@dataclass
class MemorySubject:
    make: Callable[[], Any]
    name: str
    read: Callable[..., dict[str, Any]] = _read
    write: Callable[[Any, dict[str, Any]], dict[str, Any]] = _write
    delete: Callable[[Any, str], dict[str, Any]] = _delete
    failing: Callable[[str], Any] | None = None
    sibling: Callable[[Any], Any] | None = None
    other_agent: Callable[[Any], Any] | None = None

    def plugin(self) -> Any:
        return self.make()


def declared(subject: MemorySubject) -> set[str]:
    """The optional features the plugin class declares: ``Stateful``, a ``db_path`` setting and ``close()``."""
    import inspect

    from mas.runtime.state.fields import Stateful

    cls = type(subject.plugin())
    features = set()
    if subject.failing is not None:
        features.add("failing_store")
    if issubclass(cls, Stateful):
        features.add("state_map")
    if "db_path" in inspect.signature(cls).parameters:
        features.add("store_path")
    if callable(getattr(cls, "close", None)):
        features.add("close")
    from mas.runtime.contracts.memory_contract import MemoryContract

    deleter = getattr(cls, "delete_memory", None)
    if callable(deleter) and deleter is not MemoryContract.delete_memory:
        features.add("delete")
    if subject.sibling is not None or "store_path" in features:
        features.add("shared_store")
    if "delete" in features and "shared_store" in features:
        features.add("shared_delete")
    if subject.other_agent is not None:
        features.add("agent_scopes")
        if "delete" in features:
            features.add("agent_delete")
    return features


def _word(i: int) -> str:
    return f"kitword{i:03d}zz"


def _keys(result: dict[str, Any]) -> list[str]:
    return [item["key"] for item in result["items"]]


def _holding(result: dict[str, Any], word: str) -> list[str]:
    """The keys of the items whose content holds ``word``: what a search found, not what it merely returned."""
    return [item["key"] for item in result["items"] if word in str(item["content"])]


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
    assert not _holding(s.read(p, _word(10)), _word(10)), "the old content of a rewritten key is still found"
    held = _holding(s.read(p, _word(11)), _word(11))
    assert held == ["same"], f"the new content of the rewritten key is held by {held!r}, not by one item"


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


@invariant("ME-08", "A rewrite of a key moves its version on: each write of a key is above the one before.")
def _version_moves(s: MemorySubject) -> None:
    p = s.plugin()
    first = s.write(p, {"key": "v", "content": f"{_word(60)} one"})["version"]
    second = s.write(p, {"key": "v", "content": f"{_word(61)} two"})["version"]
    third = s.write(p, {"key": "v", "content": f"{_word(63)} three"})["version"]
    other = s.write(p, {"key": "w", "content": f"{_word(62)} other"})["version"]
    assert second > first, f"a rewrite reported version {second} after {first}"
    assert third > second, f"a second rewrite reported version {third} after {second}: the version stopped moving"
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

    from mas.runtime.contracts import apis
    from mas.runtime.contracts.apis import ApiNotDeclared, declared_uses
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


def _refused(call: Callable[[], dict[str, Any]]) -> bool:
    """True when the call raised or answered with a status that is not ``ok``: a way to say it did not happen."""
    try:
        got = call()
    except Exception:  # noqa: BLE001
        return True
    return got.get("status") != "ok"


@invariant(
    "ME-18",
    "A store that fails is a failure, not an empty memory: a read and a write on a store that is down raise or answer "
    "with a status that is not ok.",
)
def _failure_is_not_emptiness(s: MemorySubject) -> None:
    assert s.failing is not None
    p = s.failing("kit-canary-secret")
    assert _refused(lambda: s.read(p, _word(150))), (
        "a read on a store that fails answered ok: it looks like no memories"
    )
    assert _refused(lambda: s.write(p, {"key": "down", "content": f"{_word(150)} down"})), (
        "a write on a store that fails answered ok: the agent believes it remembered"
    )


_STANDARD_RECORD_FIELDS = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName"}


@invariant(
    "ME-19",
    "A credential does not leak: what a failing store raises, answers, logs, prints, and the plugin's repr, hold the "
    "secret as given (not encoded).",
)
def _secret_does_not_leak(s: MemorySubject) -> None:
    import logging
    import traceback

    assert s.failing is not None
    canary = "kit-canary-9f3a7c1e"
    seen: list[str] = []

    import contextlib
    import io

    # every record made during the calls, whatever logger made it (one created during the call, or set not to
    # propagate, included): the factory sees them before any handler
    make = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make(*args, **kwargs)
        try:
            seen.append(record.getMessage())
        except Exception:  # noqa: BLE001
            seen.append(str(record.msg) + " " + str(record.args))
        if record.exc_info and record.exc_info[0] is not None:
            seen.append("".join(traceback.format_exception(*record.exc_info)))
        if record.stack_info:
            seen.append(str(record.stack_info))
        # whatever the caller put in `extra=`: the fields every record has are not it
        seen.extend(str(v) for k, v in record.__dict__.items() if k not in _STANDARD_RECORD_FIELDS)
        return record

    out, err = io.StringIO(), io.StringIO()
    root = logging.getLogger()
    before = root.level
    root.setLevel(logging.DEBUG)  # a debug line with the key counts
    logging.setLogRecordFactory(factory)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            p = s.failing(canary)
            seen.append(repr(p))
            for call in (lambda: s.read(p, _word(151)), lambda: s.write(p, {"key": "k", "content": f"{_word(151)} x"})):
                try:
                    seen.append(repr(call()))
                except Exception as exc:  # noqa: BLE001
                    seen.append("".join(traceback.format_exception(exc)))
    finally:
        logging.setLogRecordFactory(make)
        root.setLevel(before)
        seen.extend([out.getvalue(), err.getvalue()])
    leaked = [text[:120] for text in seen if canary in text]
    assert not leaked, f"the credential is in what the plugin raised, answered, logged or shows: {leaked}"


@invariant(
    "ME-20",
    "Nothing is silently cut: a very long content is refused, or it is stored whole, so that its end is found.",
)
def _long_content(s: MemorySubject) -> None:
    p = s.plugin()
    text = f"{_word(160)} " + "y" * 2_000_000 + f" {_word(161)}"
    if _refused(lambda: s.write(p, {"key": "long", "content": text})):
        return  # a store may refuse a content too big for it, as long as it says so
    assert "long" in _keys(s.read(p, _word(160))), "a long content was acknowledged and its start is not found"
    assert "long" in _keys(s.read(p, _word(161))), "a long content was acknowledged and its end was cut off"


@contextmanager
def _two_on_one_store(s: MemorySubject) -> Iterator[tuple[Any, Any, Callable[[], Any]]]:
    """Two plugins on one store and a way to open a third: the subject's ``sibling``, or one file for a path plugin."""
    if s.sibling is not None:
        first = s.plugin()
        yield first, s.sibling(first), lambda: s.sibling(first)
        return
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        template = str(Path(tmp) / "{agent_id}" / "memory.db")

        def open_one() -> Any:
            p = _at_path(s, template)
            p.agent_id = "agent-shared"
            return p

        yield open_one(), open_one(), open_one


@invariant(
    "ME-21",
    "Two plugins on one store lose nothing: what each writes at the same time is found by both and by a third.",
)
def _two_writers(s: MemorySubject) -> None:
    import threading

    with _two_on_one_store(s) as (a, b, third):
        errors: list[BaseException] = []

        def work(p: Any, base: int) -> None:
            try:
                for i in range(8):
                    s.write(p, {"key": f"w{base + i}", "content": f"{_word(300 + base + i)} written at once"})
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(a, 0)), threading.Thread(target=work, args=(b, 8))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert not any(t.is_alive() for t in threads), (
            "a writer is still running after 60 s: the writers wait on each other"
        )
        assert not errors, f"a writer failed while another wrote to the same store: {errors[0]!r}"
        for reader in (a, b, third()):
            for i in range(16):
                assert f"w{i}" in _keys(s.read(reader, _word(300 + i))), f"w{i} was written and is lost or not seen"


_KEYS = ("f1", "f10", "a/b", "a:b", "..", "UPPER", "upper", "k" * 400, "ключ-键-鍵", "with space", "dot.dot")


@invariant(
    "ME-22",
    "A key is kept as it was given and never mixed with another: keys that look alike (f1 and f10, UPPER and upper, "
    "paths, unicode) each find their own content, and two writes without a key get two keys.",
)
def _keys_are_distinct(s: MemorySubject) -> None:
    p = s.plugin()
    kept: dict[str, int] = {}
    for i, key in enumerate(_KEYS):
        if _refused(lambda i=i, key=key: s.write(p, {"key": key, "content": f"{_word(170 + i)} body of key {i}"})):
            continue  # a key the store cannot take is refused, which is allowed
        kept[key] = i
    assert len(kept) >= 6, f"the store refused most of the keys a caller can give: only {sorted(kept)} were taken"
    for key, i in kept.items():
        held = _holding(s.read(p, _word(170 + i)), _word(170 + i))
        assert held == [key], f"the content written under the key {key[:20]!r} came back under {held!r}"
    first = s.write(p, {"content": f"{_word(190)} no key one"})["key"]
    second = s.write(p, {"content": f"{_word(191)} no key two"})["key"]
    assert first != second, f"two writes without a key got the same key {first!r}"
    assert first in _keys(s.read(p, _word(190))) and second in _keys(s.read(p, _word(191))), (
        "a write without a key is not found under the key it was given"
    )


def _same(a: Any, b: Any) -> bool:
    """Equal and of the same type, all the way down: 1 is not 1.0 and not True, in a list or an object too."""
    if isinstance(a, dict) and isinstance(b, dict):  # a subclass (OrderedDict) is still an object
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    return type(a) is type(b) and a == b


@invariant(
    "ME-23",
    "Metadata keeps its types: numbers, booleans, null, text that looks like a number, lists and nested objects come "
    "back equal.",
)
def _metadata_types(s: MemorySubject) -> None:
    p = s.plugin()
    meta = {"i": 1, "f": 1.5, "t": True, "off": False, "n": None, "s": "1", "l": [1, "a", None], "d": {"x": {"y": [2]}}}
    s.write(p, {"key": "types", "content": f"{_word(175)} typed", "metadata": copy.deepcopy(meta)})
    item = next(it for it in s.read(p, _word(175))["items"] if it["key"] == "types")
    for k, v in meta.items():
        got = item["metadata"].get(k, "<missing>")
        assert _same(got, v), f"the metadata {k}={v!r} came back as {got!r}"


@invariant("ME-24", "A retried write adds nothing: the same write twice leaves one item under the key.")
def _retry_adds_nothing(s: MemorySubject) -> None:
    p = s.plugin()
    payload = {"key": "retry", "content": f"{_word(176)} same again", "metadata": {"who": "me"}}
    s.write(p, copy.deepcopy(payload))
    s.write(p, copy.deepcopy(payload))
    got = _keys(s.read(p, _word(176)))
    assert got == ["retry"], f"the same write twice left {got!r}"


@invariant(
    "ME-25",
    "The exact match comes first: a read for the whole content of an item returns that item ahead of the items that "
    "only contain it.",
)
def _best_match_first(s: MemorySubject) -> None:
    p = s.plugin()
    word = _word(180)
    texts = [word, f"{word} beta", f"{word} beta gamma delta"]
    for i, text in enumerate(texts):
        s.write(p, {"key": f"b{i}", "content": text})
    for i, text in enumerate(texts):
        got = _keys(s.read(p, text, 3))
        assert got[:1] == [f"b{i}"], f"a read for the exact content of b{i} ({text!r}) returned {got!r}"


@invariant(
    "ME-26",
    "has_more is true when the limit cut the answer: with six matches and a limit of three, the read says so.",
)
def _has_more(s: MemorySubject) -> None:
    p = s.plugin()
    for i in range(6):
        s.write(p, {"key": f"m{i}", "content": f"morematches text {_word(185 + i)}"})
    got = s.read(p, "morematches", 3)
    assert len(got["items"]) == 3, f"a limit of 3 on six matches returned {len(got['items'])} items"
    assert got["has_more"] is True, "the limit cut three matches off and has_more is not true"
    exact = s.read(p, "morematches", 6)
    assert len(exact["items"]) == 6 and exact["has_more"] is False, (
        "a limit equal to the six matches returned everything, and has_more is not false"
    )
    whole = s.read(p, "morematches", 50)
    assert whole["has_more"] is False, "everything was returned and has_more is not false"


@invariant("ME-27", "close() can be called twice.")
def _close_is_safe(s: MemorySubject) -> None:
    p = s.plugin()
    s.write(p, {"key": "c", "content": f"{_word(195)} before close"})
    p.close()
    p.close()


@invariant(
    "ME-28",
    "A delete removes one item: a search no longer finds it, the other items are still found, and the answer says an "
    "item was deleted.",
)
def _delete_removes(s: MemorySubject) -> None:
    p = s.plugin()
    for i in range(3):
        s.write(p, {"key": f"d{i}", "content": f"{_word(200)} deletable item {i} {_word(201 + i)}"})
    assert _keys(s.read(p, _word(200))) and "d1" in _keys(s.read(p, _word(200))), "the item to delete was not written"
    got = s.delete(p, "d1")
    assert got.get("status") == "ok", f"a delete answered {got}"
    assert got.get("key") == "d1" and got.get("deleted") is True, f"a delete of an existing key answered {got}"
    after = _keys(s.read(p, _word(200)))
    assert "d1" not in after, f"the item was deleted and a search still finds it: {after!r}"
    assert "d0" in after and "d2" in after, f"a delete took other items with it: {after!r}"
    assert not _holding(s.read(p, _word(202)), _word(202)), "the deleted item is still found by its own words"


@invariant(
    "ME-29",
    "Deleting what is not there is not an error: an unknown key, and a key already deleted, answer ok with "
    "deleted false, and nothing else changes.",
)
def _delete_missing(s: MemorySubject) -> None:
    p = s.plugin()
    s.write(p, {"key": "keep", "content": f"{_word(205)} stays"})
    for key in ("never-written", "keep-not"):
        got = s.delete(p, key)
        assert got.get("status") == "ok" and got.get("deleted") is False, f"a delete of {key!r} answered {got}"
    assert _holding(s.read(p, _word(205)), _word(205)) == ["keep"], (
        "a delete of a key that is not there changed another item"
    )
    s.delete(p, "keep")
    again = s.delete(p, "keep")
    assert again.get("status") == "ok" and again.get("deleted") is False, f"a second delete answered {again}"
    assert not _holding(s.read(p, _word(205)), _word(205)), "the deleted item came back"


@invariant(
    "ME-30",
    "A deleted key can be written again: the new content is found and the old content is not.",
)
def _write_after_delete(s: MemorySubject) -> None:
    p = s.plugin()
    s.write(p, {"key": "again", "content": f"{_word(206)} first life"})
    s.delete(p, "again")
    wrote = s.write(p, {"key": "again", "content": f"{_word(207)} second life"})
    assert wrote.get("status") == "ok", f"a write after a delete answered {wrote}"
    assert _holding(s.read(p, _word(207)), _word(207)) == ["again"], "the rewritten item is not found"
    assert not _holding(s.read(p, _word(206)), _word(206)), "the content from before the delete is still found"


@invariant(
    "ME-31",
    "A delete is durable and shared: after one plugin deletes an item, every plugin on the store, one opened "
    "afterwards included, no longer finds it and still finds the others.",
)
def _delete_is_shared(s: MemorySubject) -> None:
    with _two_on_one_store(s) as (a, b, third):
        for i in range(3):
            s.write(a, {"key": f"x{i}", "content": f"{_word(210)} shared item {i} {_word(211 + i)}"})
        got = s.delete(b, "x1")
        assert got.get("status") == "ok" and got.get("deleted") is True, (
            f"a delete through a second plugin answered {got}"
        )
        for reader in (a, b, third()):
            assert not _holding(s.read(reader, _word(212)), _word(212)), (
                "an item deleted through one plugin is still found by another on the same store"
            )
            held = sorted(_holding(s.read(reader, _word(210)), _word(210)))
            assert held == ["x0", "x2"], f"after the delete the store holds {held!r}, not the two other items"


@invariant(
    "ME-32",
    "Agents on one store keep the same key apart: two agents that write the same key each read only their own "
    "content, and a rewrite by one leaves the other's item and version as they were.",
)
def _agents_keep_keys_apart(s: MemorySubject) -> None:
    assert s.other_agent is not None
    a = s.plugin()
    b = s.other_agent(a)
    first = s.write(a, {"key": "same-key", "content": f"{_word(215)} written by the first agent"})
    s.write(b, {"key": "same-key", "content": f"{_word(216)} written by the second agent"})
    assert _holding(s.read(a, _word(215)), _word(215)) == ["same-key"], "the first agent lost what it wrote"
    assert not _holding(s.read(a, _word(216)), _word(216)), "an agent reads what another agent wrote under its key"
    assert _holding(s.read(b, _word(216)), _word(216)) == ["same-key"], "the second agent does not find what it wrote"
    assert not _holding(s.read(b, _word(215)), _word(215)), "an agent reads what another agent wrote under its key"
    s.write(b, {"key": "same-key", "content": f"{_word(217)} rewritten by the second agent"})
    assert _holding(s.read(a, _word(215)), _word(215)) == ["same-key"], "a rewrite by one agent replaced another's item"
    again = s.write(a, {"key": "same-key", "content": f"{_word(220)} rewritten by the first agent"})
    assert again["version"] == first["version"] + 1, (
        f"after a rewrite by another agent, this agent's rewrite is version {again['version']}, "
        f"not {first['version'] + 1}: the two agents share a version"
    )


@invariant(
    "ME-33",
    "An agent forgets only its own: deleting a key leaves an item that another agent holds under the same key, and "
    "the other agent's delete of it works.",
)
def _agents_forget_their_own(s: MemorySubject) -> None:
    assert s.other_agent is not None
    a = s.plugin()
    b = s.other_agent(a)
    s.write(a, {"key": "shared-name", "content": f"{_word(218)} held by the first agent"})
    s.write(b, {"key": "shared-name", "content": f"{_word(219)} held by the second agent"})
    got = s.delete(b, "shared-name")
    assert got.get("status") == "ok" and got.get("deleted") is True, f"a delete of an agent's own key answered {got}"
    assert not _holding(s.read(b, _word(219)), _word(219)), "an agent's own item is still found after its delete"
    assert _holding(s.read(a, _word(218)), _word(218)) == ["shared-name"], (
        "a delete by one agent took another agent's item with the same key"
    )
    got = s.delete(b, "shared-name")
    assert got.get("status") == "ok" and got.get("deleted") is False, (
        f"a second delete by the same agent answered {got}: it removed another agent's item"
    )
    assert _holding(s.read(a, _word(218)), _word(218)) == ["shared-name"], "another agent's item is gone"


KIT = Kit(INVARIANTS, "memory", declared)
run_invariants = KIT.run


class MemoryConformance(PluginConformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    subject_type = MemorySubject
    #: ``failing(secret)`` and ``sibling(plugin)``, the hooks of :class:`MemorySubject`; without them ME-18, ME-19 and
    #: (for a plugin with no store path) ME-21 and ME-31 are reported as not checked.
    failing: ClassVar[Callable[[str], Any] | None] = None
    sibling: ClassVar[Callable[[Any], Any] | None] = None
    #: ``other_agent(plugin)``: a plugin on the store the first one uses, for a different agent (ME-32, ME-33).
    other_agent: ClassVar[Callable[[Any], Any] | None] = None

    @classmethod
    def _hook(cls, name: str) -> Any:
        """A hook as it was written, a plain function or a ``staticmethod``: never bound to the test class."""
        for klass in cls.__mro__:
            if name in klass.__dict__:
                hook = klass.__dict__[name]
                if isinstance(hook, (staticmethod, classmethod)):
                    return hook.__get__(None, cls)
                return hook
        return None

    def _subject(self) -> Any:
        return MemorySubject(
            self.make_plugin,
            self.plugin_name or type(self.make_plugin()).__name__,
            failing=self._hook("failing"),
            sibling=self._hook("sibling"),
            other_agent=self._hook("other_agent"),
        )
