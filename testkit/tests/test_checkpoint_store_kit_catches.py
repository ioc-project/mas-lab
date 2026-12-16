#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The checkpoint store kit is mutation-tested: each broken store turns its named invariant red; registered pass."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from mas.library.standard.plugins.checkpoint import InMemoryCheckpointStore, JsonCheckpointStore
from mas.runtime.registry import get_registry
from mas.testkit.contracts.checkpoint_store import (
    INVARIANTS,
    CheckpointStoreConformance,
    CheckpointStoreSubject,
    run_invariants,
)


class Good(InMemoryCheckpointStore):
    pass


class Aliases(Good):
    """Keeps the caller's own snapshot, not a copy."""

    def save(self, snapshot, *, label=""):
        path = super().save(snapshot, label=label)
        self.snapshots[path] = snapshot
        return path

    def load_payload(self, path):
        return self.snapshots[path]


class Overwrites(Good):
    def save(self, snapshot, *, label=""):
        self.counter = 0
        return super().save(snapshot, label=label)


class Invents(Good):
    def load_payload(self, path):
        try:
            return super().load_payload(path)
        except FileNotFoundError:
            return {"version": 2}


class Drops(Good):
    def load_payload(self, path):
        data = super().load_payload(path)
        data.pop("extra", None)
        return data


class KeepsAll(Good):
    def retain(self, session_id, mode, n):
        return None


class KeepsNone(Good):
    def retain(self, session_id, mode, n):
        self.snapshots.clear()


class WrongScope(Good):
    def retain(self, session_id, mode, n):
        keep = 1 if mode == "single" else n if mode == "last_n" else len(self.snapshots)
        for path in sorted(self.snapshots)[:-keep] if keep else list(self.snapshots):
            del self.snapshots[path]


class DeletesFirst(Good):
    """Clears the old checkpoints before it checks and writes the new one."""

    def save(self, snapshot, *, label=""):
        self.snapshots.clear()
        return super().save(snapshot, label=label)


class LeaksEnvironment(Good):
    def save(self, snapshot, *, label=""):
        return super().save({**snapshot, "env": dict(os.environ)}, label=label)


class LosesKernelState(Good):
    """Keeps the kernel's state without its counters: a restored kernel numbers its calls again from the start."""

    def load_payload(self, path):
        data = super().load_payload(path)
        data["kernel"] = {k: v for k, v in data["kernel"].items() if k != "run"}
        return data


class ExpandsReferences(Good):
    """Replaces a secret reference by the value the environment holds under its name, as it saves."""

    def save(self, snapshot, *, label=""):
        def walk(node):
            if isinstance(node, dict):
                if set(node) == {"secret"}:
                    return os.environ.get("MAS_KIT_ENV_SECRET", "")
                return {k: walk(v) for k, v in node.items()}
            if isinstance(node, list):
                return [walk(v) for v in node]
            return node

        return super().save(walk(snapshot), label=label)


class AtomicDisk(JsonCheckpointStore):
    """A disk store that writes a temporary file and renames it over the checkpoint."""

    def save(self, snapshot, *, label=""):
        self.turn_counter += 1
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in (label or f"turn-{self.turn_counter:04d}"))
        path = self.directory / f"{safe}.checkpoint.json"
        payload = dict(snapshot) if snapshot.get("version") == 2 else {"version": 1, "kernel": snapshot}
        if self.payload_validator is not None:
            self.payload_validator(payload)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temporary, path)
        return path


class TornDisk(JsonCheckpointStore):
    """Truncates the checkpoint in place and writes into it: a write that fails leaves half a file."""

    def save(self, snapshot, *, label=""):
        self.turn_counter += 1
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in (label or f"turn-{self.turn_counter:04d}"))
        path = self.directory / f"{safe}.checkpoint.json"
        payload = dict(snapshot) if snapshot.get("version") == 2 else {"version": 1, "kernel": snapshot}
        if self.payload_validator is not None:
            self.payload_validator(payload)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(CheckpointStoreSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (Aliases, "CS-02"),
    (Overwrites, "CS-03"),
    (Invents, "CS-04"),
    (Drops, "CS-01"),
    (DeletesFirst, "CS-08"),
    (LeaksEnvironment, "CS-09"),
    (KeepsAll, "CS-05"),
    (WrongScope, "CS-06"),
    (LosesKernelState, "CS-10"),
    (ExpandsReferences, "CS-11"),
]


def test_good_is_correct() -> None:
    got = {i: verdict(Good, i) for i in INVARIANTS}
    assert {i: v for i, v in got.items() if i != "CS-07"} == {i: "ok" for i in got if i != "CS-07"}
    assert got["CS-07"] == "skip"


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_but_the_disk_one_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS) - {"CS-07"}


def test_a_disk_store_that_writes_in_place_is_caught_and_an_atomic_one_is_not() -> None:
    assert verdict(AtomicDisk, "CS-08") == "ok"
    assert verdict(AtomicDisk, "CS-07") == "ok"
    assert verdict(TornDisk, "CS-08") in ("fail", "error")


def test_a_store_that_forgets_its_directory_is_caught(tmp_path) -> None:
    from dataclasses import dataclass, field

    @dataclass
    class Forgets:
        directory: object = tmp_path
        mem: dict = field(default_factory=dict)

        def save(self, snapshot, *, label=""):

            p = Path(f"{label or 'c'}-{len(self.mem)}.checkpoint.json")
            self.mem[p] = snapshot
            return p

        def load_payload(self, path):
            return self.mem[path]

        def list_checkpoints(self):
            return list(self.mem)

        def retain(self, session_id, mode, n):
            return None

    assert verdict(Forgets, "CS-07") in ("fail", "error")


class TestGoodConformance(CheckpointStoreConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "checkpoint_store")


REGISTERED = _registered()


@pytest.mark.parametrize("name", REGISTERED)
def test_registered_store_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("checkpoint_store", name).load_class()
    rows = run_invariants(CheckpointStoreSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []
