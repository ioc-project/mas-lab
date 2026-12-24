#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The memory kit is mutation-tested: each broken memory turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
import os
import threading
from dataclasses import dataclass
from typing import Any

import pytest
from kit_rows import one_row
from mas.runtime.registry import get_registry
from mas.runtime.state.fields import PluginState, Stateful, state_field
from mas.testkit.contracts.memory import INVARIANTS, MemoryConformance, MemorySubject, run_invariants

_FILE_LOCK = threading.Lock()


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

    @staticmethod
    def failing(secret: str) -> "Good":
        return Failing(secret)

    @staticmethod
    def other_agent(plugin: "Good") -> "Good":
        """Another agent of this plugin: a plugin of its own, with its own store."""
        other = type(plugin)()
        other.agent_id = "agent-two"
        return other

    def write_memory(self, memory_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        with _FILE_LOCK:  # two plugins on one file take turns: read what is there, add, replace
            self._found("")  # take what other plugins on the same file wrote since, so that this write keeps it
            key = str(payload.get("key") or f"auto-{len(self.state.docs)}")
            self.state.docs[key] = str(payload.get("content", ""))
            self._meta[key] = copy.deepcopy(payload.get("metadata") or {})
            self.state.versions[key] = self.state.versions.get(key, 0) + 1
            f = self._file()
            if f:
                import json

                f.parent.mkdir(parents=True, exist_ok=True)
                tmp = f.with_suffix(f".{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps([self.state.docs, self._meta]))
                os.replace(tmp, f)  # a process killed in the middle leaves the old file or the new one, whole
            return {"status": "ok", "key": key, "version": self.state.versions[key]}

    def close(self) -> None:
        """Nothing is held open."""

    def delete_memory(self, memory_type: str, key: str) -> dict[str, Any]:
        with _FILE_LOCK:
            self._found("")  # take what other plugins on the same file wrote, so a delete keeps it
            found = self.state.docs.pop(key, None) is not None
            self._meta.pop(key, None)
            self.state.versions.pop(key, None)
            f = self._file()
            if f and found:
                import json

                f.write_text(json.dumps([self.state.docs, self._meta]))
            return {"status": "ok", "key": key, "deleted": found}

    def _found(self, search: str) -> list[tuple[str, str]]:
        f = self._file()
        if f and f.exists():
            import json

            stored = json.loads(f.read_text())
            self.state.docs.clear()  # the file is the store: what another plugin deleted is gone here too
            self.state.docs.update(stored[0])
            self._meta.clear()
            self._meta.update(stored[1])
        needle = search.strip().casefold()
        return [(k, v) for k, v in self.state.docs.items() if needle and needle in v.casefold()]

    def read_memory(self, memory_type: str, *, search: str = "", limit: int | None = None, **kw: Any) -> dict[str, Any]:
        hits = self._found(search)
        more = limit is not None and len(hits) > max(limit, 0)
        if limit is not None:
            hits = hits[: max(limit, 0)]
        items = [
            {"key": k, "content": v, "metadata": {"score": 1.0, **copy.deepcopy(self._meta.get(k, {}))}}
            for k, v in hits
        ]
        return {"status": "ok", "items": items, "count": len(items), "has_more": more}


class Failing(Good):
    """A store that is down: every call raises, and says nothing of the credential it holds."""

    def __init__(self, secret: str = "") -> None:
        super().__init__()
        self._secret = secret

    def read_memory(self, memory_type, **kw):
        raise ConnectionError("the memory service is unreachable")

    def write_memory(self, memory_type, payload):
        raise ConnectionError("the memory service is unreachable")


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


class StuckVersion(Good):
    """The version moves on once and stays there: it reads the stored version back as a first one."""

    def write_memory(self, memory_type, payload):
        out = super().write_memory(memory_type, payload)
        return {**out, "version": min(out["version"], 2)}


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


class SilentEmpty(Good):
    """A store that is down reads as an empty memory and takes writes it drops."""

    @staticmethod
    def failing(secret: str) -> "Good":
        class Down(Good):
            def read_memory(self, memory_type, **kw):
                return {"status": "ok", "items": [], "count": 0, "has_more": False}

            def write_memory(self, memory_type, payload):
                return {"status": "ok", "key": str(payload.get("key", "k")), "version": 1}

        return Down()


class Leaks(Good):
    """A failure that carries the credential, in the error and in the log."""

    @staticmethod
    def failing(secret: str) -> "Good":
        import logging

        class Down(Good):
            def read_memory(self, memory_type, **kw):
                logging.getLogger("kit.memory").warning("calling with key %s", secret)
                raise ConnectionError(f"401 for key {secret}")

            def write_memory(self, memory_type, payload):
                raise ConnectionError(f"401 for key {secret}")

        return Down()


class Truncates(Good):
    def write_memory(self, memory_type, payload):
        return super().write_memory(memory_type, {**payload, "content": str(payload.get("content", ""))[:100_000]})


class LosesOthers(Good):
    """Writes its own documents to the file and forgets what another plugin on the file wrote."""

    def write_memory(self, memory_type, payload):
        out = Good.write_memory(self, memory_type, payload)
        f = self._file()
        if f:
            import json

            f.write_text(json.dumps([{k: v for k, v in self.state.docs.items() if k in self._mine}, self._meta]))
        return out

    @property
    def _mine(self):
        return self.__dict__.setdefault("_mine_keys", set()) | set(self.state.docs)

    def _found(self, search):
        return [
            (k, v) for k, v in self.state.docs.items() if search.strip() and search.strip().casefold() in v.casefold()
        ]


class FoldsKeys(Good):
    """Keys are folded to lower case: UPPER and upper are one."""

    def write_memory(self, memory_type, payload):
        key = payload.get("key")
        return super().write_memory(memory_type, {**payload, "key": str(key).lower()} if key else payload)


class StringifiesMetadata(Good):
    def read_memory(self, memory_type, **kw):
        out = super().read_memory(memory_type, **kw)
        for item in out["items"]:
            item["metadata"] = {k: (v if k == "score" else str(v)) for k, v in item["metadata"].items()}
        return out


class AppendsRetries(Good):
    """A write of the same text again adds a second item under the key."""

    def write_memory(self, memory_type, payload):
        key = payload.get("key")
        if key and self.state.docs.get(str(key)) == str(payload.get("content", "")):
            self.state.docs[f"{key}\x00again"] = str(payload.get("content", ""))
            return {"status": "ok", "key": str(key), "version": self.state.versions[str(key)]}
        return super().write_memory(memory_type, payload)

    def _found(self, search):
        return [(k.split("\x00")[0], v) for k, v in super()._found(search)]


class BestLast(Good):
    def read_memory(self, memory_type, **kw):
        out = super().read_memory(memory_type, **kw)
        out["items"].reverse()
        return out


class NoHasMore(Good):
    def read_memory(self, memory_type, **kw):
        return {**super().read_memory(memory_type, **kw), "has_more": False}


class MoreAtTheLimit(Good):
    """Says there is more when the limit equals the number of matches."""

    def read_memory(self, memory_type, **kw):
        out = super().read_memory(memory_type, **kw)
        limit = kw.get("limit")
        if limit is not None and out["count"] == limit:
            out["has_more"] = True
        return out


class NestedFloats(Good):
    """Turns the integers nested in metadata into floats, as a JSON round trip in another language can."""

    def read_memory(self, memory_type, **kw):
        out = super().read_memory(memory_type, **kw)

        def fix(v):
            if isinstance(v, list):
                return [fix(x) for x in v]
            if isinstance(v, dict):
                return {k: fix(x) for k, x in v.items()}
            return float(v) if type(v) is int else v

        for item in out["items"]:
            item["metadata"] = {
                k: (v if k == "score" or not isinstance(v, (list, dict)) else fix(v))
                for k, v in item["metadata"].items()
            }
        return out


class PrintsTheKey(Good):
    """A failure that prints the credential to stderr and logs it on a logger that does not propagate."""

    @staticmethod
    def failing(secret: str) -> "Good":
        import logging
        import sys

        class Down(Good):
            def read_memory(self, memory_type, **kw):
                lg = logging.getLogger("kit.memory.quiet")
                lg.propagate = False
                lg.warning("key %s", secret)
                print(f"key {secret}", file=sys.stderr)
                raise ConnectionError("401")

            def write_memory(self, memory_type, payload):
                raise ConnectionError("401")

        return Down()


class LogsOnAQuietLogger(Good):
    """Logs the credential, at debug, on a logger made during the call that does not propagate. Prints nothing."""

    @staticmethod
    def failing(secret: str) -> "Good":
        import logging

        class Down(Good):
            def read_memory(self, memory_type, **kw):
                lg = logging.getLogger("kit.memory.fresh")
                lg.propagate = False
                lg.debug("key %s", secret)
                raise ConnectionError("401")

            def write_memory(self, memory_type, payload):
                raise ConnectionError("401")

        return Down()


class LogsATraceback(Good):
    """Logs the credential only inside a traceback and an `extra` field, while the app has its own log handler."""

    @staticmethod
    def failing(secret: str) -> "Good":
        import logging

        class Down(Good):
            def read_memory(self, memory_type, **kw):
                try:
                    raise ValueError("bad " + secret)
                except ValueError:
                    logging.getLogger("kit.memory.tb").error("failed", exc_info=True)
                raise ConnectionError("401")

            def write_memory(self, memory_type, payload):
                raise ConnectionError("401")

        return Down()


class CloseTwiceRaises(Good):
    def close(self) -> None:
        if getattr(self, "_closed", False):
            raise RuntimeError("already closed")
        self._closed = True


class Undeleted(Good):
    """A delete says it deleted, and takes nothing away."""

    def delete_memory(self, memory_type, key):
        return {"status": "ok", "key": key, "deleted": True}


class DeleteMissingErrors(Good):
    """Deleting a key that is not there is answered as a failure."""

    def delete_memory(self, memory_type, key):
        if key not in self.state.docs:
            return {"status": "error", "error": f"no item {key!r}"}
        return super().delete_memory(memory_type, key)


class NoRewriteAfterDelete(Good):
    """A deleted key is gone for good: a later write to it is acknowledged and not kept."""

    def delete_memory(self, memory_type, key):
        self._gone = {*getattr(self, "_gone", set()), key}
        return super().delete_memory(memory_type, key)

    def write_memory(self, memory_type, payload):
        key = str(payload.get("key") or "")
        if key in getattr(self, "_gone", set()):
            return {"status": "ok", "key": key, "version": 1}
        return super().write_memory(memory_type, payload)


class DeletesOnlyHere(Good):
    """A delete takes the item out of this plugin and not out of the store: the others still hold it."""

    def delete_memory(self, memory_type, key):
        found = self.state.docs.pop(key, None) is not None
        return {"status": "ok", "key": key, "deleted": found}


class Tenant:
    """Agents on one store: a dict that every plugin made from it shares, where a key belongs to one agent."""

    plugin_id = "kit-tenant-memory"

    def __init__(self, store: dict | None = None, agent_id: str = "agent-one") -> None:
        self.store = {} if store is None else store
        self.agent_id = agent_id

    @staticmethod
    def sibling(plugin: "Tenant") -> "Tenant":
        return type(plugin)(plugin.store, plugin.agent_id)

    @staticmethod
    def other_agent(plugin: "Tenant") -> "Tenant":
        return type(plugin)(plugin.store, "agent-two")

    def _slot(self, key: str) -> tuple[str, str]:
        return (self.agent_id, key)

    def _mine(self, slot: tuple[str, str]) -> bool:
        return slot[0] == self.agent_id

    def _version(self, key: str) -> int:
        return self.store[self._slot(key)][1] + 1 if self._slot(key) in self.store else 1

    def write_memory(self, memory_type, payload):
        key = str(payload.get("key") or f"auto-{len(self.store)}")
        version = self._version(key)
        self.store[self._slot(key)] = (str(payload.get("content", "")), version)
        return {"status": "ok", "key": key, "version": version}

    def delete_memory(self, memory_type, key):
        return {"status": "ok", "key": key, "deleted": self.store.pop(self._slot(key), None) is not None}

    def read_memory(self, memory_type, *, search="", limit=None, **kw):
        needle = search.strip().casefold()
        hits = [(slot[1], v[0]) for slot, v in self.store.items() if self._mine(slot) and needle in v[0].casefold()]
        items = [{"key": k, "content": text, "metadata": {}} for k, text in hits if needle]
        return {"status": "ok", "items": items, "count": len(items), "has_more": False}


class TenantReadsOthers(Tenant):
    """A read returns the items of every agent on the store."""

    def _mine(self, slot):
        return True


class TenantSharesKeys(Tenant):
    """The agent is not part of the slot: two agents that write one key write one item."""

    def _slot(self, key):
        return ("*", key)

    def _mine(self, slot):
        return True


class TenantSharesVersions(Tenant):
    """The version of a key counts the writes of every agent."""

    def _version(self, key):
        return 1 + max((v[1] for (_, k), v in self.store.items() if k == key), default=0)


class TenantDeletesForAll(Tenant):
    """A delete removes the key for every agent."""

    def delete_memory(self, memory_type, key):
        slots = [slot for slot in self.store if slot[1] == key]
        for slot in slots:
            del self.store[slot]
        return {"status": "ok", "key": key, "deleted": any(slot[0] == self.agent_id for slot in slots)}


def verdict(cls: type, inv_id: str) -> str:
    if cls is Shared:
        Shared.shared = {}
    subject = MemorySubject(
        cls,
        cls.__name__,
        failing=getattr(cls, "failing", None),
        sibling=getattr(cls, "sibling", None),
        other_agent=getattr(cls, "other_agent", None),
    )
    return one_row(run_invariants(subject, [inv_id]))[2]


MUTANTS = [
    (BadShape, "ME-01"),
    (Forgets, "ME-02"),
    (Duplicates, "ME-03"),
    (Consumes, "ME-04"),
    (Aliases, "ME-05"),
    (Raises, "ME-06"),
    (IgnoresLimit, "ME-07"),
    (Unversioned, "ME-08"),
    (StuckVersion, "ME-08"),
    (Shared, "ME-09"),
    (MutatesPayload, "ME-10"),
    (Hidden, "ME-11"),
    (Unreverted, "ME-12"),
    (SharedFile, "ME-13"),
    (DropsProvenance, "ME-14"),
    (WritesOnClose, "ME-16"),
    (SilentEmpty, "ME-18"),
    (Leaks, "ME-19"),
    (Truncates, "ME-20"),
    (LosesOthers, "ME-21"),
    (FoldsKeys, "ME-22"),
    (StringifiesMetadata, "ME-23"),
    (AppendsRetries, "ME-24"),
    (BestLast, "ME-25"),
    (NoHasMore, "ME-26"),
    (MoreAtTheLimit, "ME-26"),
    (NestedFloats, "ME-23"),
    (PrintsTheKey, "ME-19"),
    (LogsOnAQuietLogger, "ME-19"),
    (LogsATraceback, "ME-19"),
    (CloseTwiceRaises, "ME-27"),
    (Undeleted, "ME-28"),
    (DeleteMissingErrors, "ME-29"),
    (NoRewriteAfterDelete, "ME-30"),
    (DeletesOnlyHere, "ME-31"),
]
#: Memories that share one store between agents, for the checks that need another agent (ME-32, ME-33).
TENANT_MUTANTS = [
    (TenantReadsOthers, "ME-32"),
    (TenantSharesKeys, "ME-32"),
    (TenantSharesVersions, "ME-32"),
    (TenantDeletesForAll, "ME-33"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL = {
    "BadShape": {"ME-07"},
    "Forgets": {"ME-20"},
    "Aliases": {"ME-26", "ME-28", "ME-29"},
    "IgnoresLimit": {"ME-26"},
    "Duplicates": {"ME-13", "ME-14", "ME-16", "ME-21", "ME-23", "ME-24", "ME-28", "ME-29", "ME-31", "ME-33"},
    "DropsProvenance": {"ME-23"},
    "StringifiesMetadata": {"ME-14"},
    "WritesOnClose": {"ME-13", "ME-21", "ME-31"},
    "LosesOthers": {"ME-13", "ME-16", "ME-31"},
    "Hidden": {"ME-12", "ME-08", "ME-14", "ME-23", "ME-28", "ME-29", "ME-32", "ME-33"},
    "Unreverted": {"ME-11", "ME-28", "ME-29", "ME-33"},
    "Shared": {"ME-02", "ME-03", "ME-24", "ME-32", "ME-33"},
    "Undeleted": {"ME-29", "ME-30", "ME-31", "ME-33"},
    "DeleteMissingErrors": {"ME-31", "ME-33"},
    "Unversioned": {"ME-32"},
}
TENANT_COLLATERAL = {"TenantSharesKeys": {"ME-33"}}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    # ME-15 is the kernel's chokepoint; ME-17 (the state gate) is mutated in the api_gate delegation/inbox/state file
    assert {i for _, i in MUTANTS} | {i for _, i in TENANT_MUTANTS} | {"ME-15", "ME-17"} == set(INVARIANTS)


def test_tenant_is_correct() -> None:
    """The reference for agents that share a store passes every check that needs a sibling or another agent."""
    assert {i: verdict(Tenant, i) for i in ("ME-21", "ME-31", "ME-32", "ME-33")} == dict.fromkeys(
        ("ME-21", "ME-31", "ME-32", "ME-33"), "ok"
    )


@pytest.mark.parametrize(("cls", "inv_id"), TENANT_MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in TENANT_MUTANTS])
def test_a_store_shared_by_agents_that_mixes_them_up_is_caught(cls: type, inv_id: str) -> None:
    red = {i for i in ("ME-21", "ME-31", "ME-32", "ME-33") if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | TENANT_COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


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
    for inv_id in ("ME-11", "ME-12", "ME-13", "ME-16", "ME-18", "ME-19", "ME-21", "ME-27", "ME-31", "ME-32", "ME-33"):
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
    failing = staticmethod(Good.failing)


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "memory")


def test_a_hook_written_as_a_plain_function_is_not_bound_to_the_test_class() -> None:
    from mas.testkit.contracts.memory import MemoryConformance

    def down(secret: str):
        return Leaks.failing(secret)

    class T(MemoryConformance):
        plugin_class = Good
        failing = down

    assert T._hook("failing") is down
    assert T._hook("sibling") is None
    assert T()._subject().failing("s") is not None


def test_a_hook_written_as_a_classmethod_is_callable() -> None:
    from mas.testkit.contracts.memory import MemoryConformance

    class T(MemoryConformance):
        plugin_class = Good

        @classmethod
        def failing(cls, secret: str):
            return Leaks.failing(secret)

    assert callable(T._hook("failing")) and T._hook("failing")("s") is not None


def test_metadata_objects_of_a_subclass_are_the_same_as_plain_ones() -> None:
    from collections import OrderedDict

    from mas.testkit.contracts.memory import _same

    assert _same(OrderedDict(a=[1, {"b": 2}]), {"a": [1, {"b": 2}]})
    assert not _same({"a": [1]}, {"a": [1.0]}) and not _same({"a": True}, {"a": 1})


def test_a_credential_in_a_traceback_is_caught_even_when_the_app_has_a_log_handler() -> None:
    import io
    import logging

    sink = logging.StreamHandler(io.StringIO())
    root = logging.getLogger()
    root.addHandler(sink)
    try:
        assert verdict(LogsATraceback, "ME-19") in ("fail", "error")
    finally:
        root.removeHandler(sink)
