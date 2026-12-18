#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The memory kit is mutation-tested: each broken memory turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from typing import Any

import pytest
from kit_rows import one_row
from mas.runtime.registry import get_registry
from mas.runtime.state.fields import PluginState, Stateful, state_field
from mas.testkit.contracts.memory import INVARIANTS, MemoryConformance, MemorySubject, run_invariants


@dataclass
class _Docs(PluginState):
    docs: dict[str, str] = state_field(default_factory=dict)
    versions: dict[str, int] = state_field(default_factory=dict)


class Good(Stateful):
    """A dict of key to text; a search is a case-folded substring match."""

    plugin_id = "kit-good-memory"
    USES = frozenset({"state.save", "state.restore"})
    agent_id = "default"

    def __init__(self, db_path: str = "") -> None:
        self.state = _Docs()
        self._tpl = db_path
        self._meta: dict[str, dict] = {}

    def _file(self):
        from pathlib import Path

        return Path(self._tpl.replace("{agent_id}", self.agent_id)) if self._tpl else None

    def write_memory(self, memory_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        key = str(payload.get("key") or f"auto-{len(self.state.docs)}")
        self.state.docs[key] = str(payload.get("content", ""))
        self._meta[key] = copy.deepcopy(payload.get("metadata") or {})
        self.state.versions[key] = self.state.versions.get(key, 0) + 1
        f = self._file()
        if f:
            import json

            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps([self.state.docs, self._meta]))
            os.replace(tmp, f)  # a process killed in the middle leaves the old file or the new one, whole
        return {"status": "ok", "key": key, "version": self.state.versions[key]}

    def _found(self, search: str) -> list[tuple[str, str]]:
        f = self._file()
        if f and f.exists():
            import json

            self.state.docs.update(json.loads(f.read_text())[0])
        needle = search.strip().casefold()
        return [(k, v) for k, v in self.state.docs.items() if needle and needle in v.casefold()]

    def read_memory(self, memory_type: str, *, search: str = "", limit: int | None = None, **kw: Any) -> dict[str, Any]:
        hits = self._found(search)
        if limit is not None:
            hits = hits[: max(limit, 0)]
        items = [
            {"key": k, "content": v, "metadata": {"score": 1.0, **copy.deepcopy(self._meta.get(k, {}))}}
            for k, v in hits
        ]
        return {"status": "ok", "items": items, "count": len(items), "has_more": False}


class BadShape(Good):
    def read_memory(self, memory_type, **kw):
        out = super().read_memory(memory_type, **kw)
        return {**out, "count": out["count"] + 1}


class Forgets(Good):
    def write_memory(self, memory_type, payload):
        if len(str(payload.get("content", ""))) > 2500 or not str(payload.get("content", "")).strip():
            return {"status": "ok", "key": str(payload.get("key", "k")), "version": 1}
        return super().write_memory(memory_type, payload)


class Duplicates(Good):
    """A rewrite keeps the old text beside the new, both under the key."""

    def write_memory(self, memory_type, payload):
        key = str(payload.get("key") or f"auto-{len(self.state.docs)}")
        n = self.state.versions[key] = self.state.versions.get(key, 0) + 1
        self.state.docs[f"{key}\x00{n}"] = str(payload.get("content", ""))
        return {"status": "ok", "key": key, "version": n}

    def _found(self, search):
        return [(k.split("\x00")[0], v) for k, v in super()._found(search)]


class Consumes(Good):
    def read_memory(self, memory_type, **kw):
        out = super().read_memory(memory_type, **kw)
        if out["items"] and kw.get("search") == "common":
            self.state.docs.pop(out["items"][0]["key"], None)  # a read that takes what it returns
        return out


class Aliases(Good):
    def __init__(self) -> None:
        super().__init__()
        self._cache: dict[str, dict] = {}

    def read_memory(self, memory_type, *, search="", limit=None, **kw):
        if search not in self._cache:
            self._cache[search] = super().read_memory(memory_type, search=search, limit=limit)
        return self._cache[search]  # the cached answer itself, handed out again and again

    def write_memory(self, memory_type, payload):
        self._cache.clear()
        return super().write_memory(memory_type, payload)


class SharedFile(Good):
    """The agent is not part of the path: every agent reads the one file."""

    def _file(self):
        from pathlib import Path

        return Path(self._tpl.replace("{agent_id}", "shared")) if self._tpl else None


class DropsProvenance(Good):
    def read_memory(self, memory_type, **kw):
        out = super().read_memory(memory_type, **kw)
        for item in out["items"]:
            item["metadata"] = {"score": 1.0}
        return out


class Raises(Good):
    def read_memory(self, memory_type, *, search="", **kw):
        if '"' in search or "(" in search or "\x00" in search:
            raise ValueError(f"fts5: syntax error near {search!r}")
        return super().read_memory(memory_type, search=search, **kw)


class IgnoresLimit(Good):
    def read_memory(self, memory_type, *, search="", limit=None, **kw):
        return super().read_memory(memory_type, search=search)


class Unversioned(Good):
    def write_memory(self, memory_type, payload):
        return {**super().write_memory(memory_type, payload), "version": 1}


class Shared(Good):
    shared: dict[str, str] = {}  # noqa: RUF012

    def __init__(self) -> None:
        super().__init__()
        self.state.docs = Shared.shared


class MutatesPayload(Good):
    def write_memory(self, memory_type, payload):
        out = super().write_memory(memory_type, payload)
        payload.pop("metadata", None)
        payload["content"] = "consumed"
        return out


class Hidden(Good):
    """The documents live on the plugin, not in the state map, so the checkpoint does not carry them."""

    def __init__(self) -> None:
        super().__init__()
        self._docs: dict[str, str] = {}

    def write_memory(self, memory_type, payload):
        key = str(payload.get("key") or f"auto-{len(self._docs)}")
        self._docs[key] = str(payload.get("content", ""))
        return {"status": "ok", "key": key, "version": 1 + 0 * len(self._docs)}

    def _found(self, search):
        needle = search.strip().casefold()
        return [(k, v) for k, v in self._docs.items() if needle and needle in v.casefold()]


class Unreverted(Good):
    """A restore puts back the documents of the checkpoint but keeps those written since."""

    def __init__(self) -> None:
        super().__init__()
        self._seen: dict[str, str] = {}

    def write_memory(self, memory_type, payload):
        out = super().write_memory(memory_type, payload)
        self._seen[out["key"]] = str(payload.get("content", ""))
        return out

    def _found(self, search):
        needle = search.strip().casefold()
        merged = {**self._seen, **self.state.docs}
        return [(k, v) for k, v in merged.items() if needle and needle in v.casefold()]


class WritesOnClose(Good):
    """Keeps the documents in memory and puts them on file only when closed: an acknowledged write can be lost."""

    def _file(self):
        return None

    def close(self) -> None:
        import json
        from pathlib import Path

        if self._tpl:
            f = Path(self._tpl.replace("{agent_id}", self.agent_id))
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps([self.state.docs, self._meta]))


def verdict(cls: type, inv_id: str) -> str:
    if cls is Shared:
        Shared.shared = {}
    row = one_row(run_invariants(MemorySubject(cls, cls.__name__), [inv_id]))
    return row[2]


MUTANTS = [
    (BadShape, "ME-01"),
    (Forgets, "ME-02"),
    (Duplicates, "ME-03"),
    (Consumes, "ME-04"),
    (Aliases, "ME-05"),
    (Raises, "ME-06"),
    (IgnoresLimit, "ME-07"),
    (Unversioned, "ME-08"),
    (Shared, "ME-09"),
    (MutatesPayload, "ME-10"),
    (Hidden, "ME-11"),
    (Unreverted, "ME-12"),
    (SharedFile, "ME-13"),
    (DropsProvenance, "ME-14"),
    (WritesOnClose, "ME-16"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL = {
    "BadShape": {"ME-07"},
    "Duplicates": {"ME-13", "ME-14", "ME-16"},
    "WritesOnClose": {"ME-13"},
    "Hidden": {"ME-12", "ME-08", "ME-14"},
    "Unreverted": {"ME-11"},
    "Shared": {"ME-02", "ME-03"},
}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    # ME-15 is the kernel's chokepoint; ME-17 (the state gate) is mutated in the api_gate delegation/inbox/state file
    assert {i for _, i in MUTANTS} | {"ME-15", "ME-17"} == set(INVARIANTS)


def test_a_kernel_that_lets_a_blocked_write_through_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """ME-15 is a property of the kernel's chokepoint: a chokepoint that ignores the verdict lets the write reach."""
    from mas.runtime.kernel import egress_gate
    from mas.runtime.kernel.coupling import GovDecision

    assert verdict(Good, "ME-15") == "ok"
    monkeypatch.setattr(egress_gate, "run_egress_authorize_envelope", lambda ctx: GovDecision.ALLOW)
    assert verdict(Good, "ME-15") == "fail"


def test_a_memory_that_writes_on_its_own_is_caught() -> None:
    class SelfWriting(Good):
        def read_memory(self, memory_type, **kw):
            self.state.docs.setdefault("gov-block", f"{kw.get('search', '')} gov-block")  # memorizes by itself
            return super().read_memory(memory_type, **kw)

    assert verdict(SelfWriting, "ME-15") == "fail"


class Bare:
    """The reference memory without a state map and without a store path: it declares neither."""

    plugin_id = "kit-bare-memory"
    agent_id = "default"

    def __init__(self) -> None:
        self._inner = Good()

    def write_memory(self, memory_type, payload):
        return self._inner.write_memory(memory_type, payload)

    def read_memory(self, memory_type, **kw):
        return self._inner.read_memory(memory_type, **kw)


def test_a_memory_that_declares_no_state_map_and_no_store_path_is_not_held_to_them() -> None:
    # kills: the checkpoint and shared-path invariants run on, or listed as skipped for, a memory that declares neither
    for inv_id in ("ME-11", "ME-12", "ME-13", "ME-16"):
        assert verdict(Bare, inv_id) == "outside", inv_id


def test_a_memory_that_declares_a_state_map_and_has_none_is_red() -> None:
    # kills: a Stateful plugin with no state map being left out of the checkpoint contract
    class NoMap(Good):
        def __init__(self, db_path: str = "") -> None:
            super().__init__(db_path)
            self.state = None

        def write_memory(self, memory_type, payload):
            return {"status": "ok", "key": "k", "version": 1}

    assert verdict(NoMap, "ME-11") in ("fail", "error")
    assert verdict(NoMap, "ME-12") in ("fail", "error")


class TestGoodConformance(MemoryConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "memory")
