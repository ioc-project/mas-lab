#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The secret store kit is mutation-tested: each broken store turns its named invariant red; registered ones pass."""

from __future__ import annotations

import hashlib
import re

import pytest
from mas.library.standard.plugins.secrets.file_store import FileSecretStore
from mas.runtime.registry import get_registry
from mas.runtime.secrets.errors import SecretDenied, SecretMissing
from mas.runtime.secrets.ref import NAME_PATTERN, SecretRef
from mas.runtime.secrets.store import SecretInfo
from mas.runtime.secrets.value import SecretValue
from mas.testkit.contracts.secret_store import (
    INVARIANTS,
    SecretStoreConformance,
    SecretStoreSubject,
    run_invariants,
)

_NAME = re.compile(NAME_PATTERN)


class Good(FileSecretStore):
    """The file store, with the name check a store should make itself before it builds a path."""

    def _guard(self, ref: SecretRef) -> None:
        if not (_NAME.match(str(ref.name)) and _NAME.match(str(ref.key))):
            raise SecretDenied(ref, "is not a secret name")

    def get(self, ref):
        self._guard(ref)
        return super().get(ref)

    def change_token(self, ref):
        try:
            self._guard(ref)
        except SecretDenied:
            return None
        return super().change_token(ref)


class Mangles(Good):
    def get(self, ref):
        got = super().get(ref)
        return SecretValue(got.reveal_bytes()[:-1], name=ref.name)


class Invents(Good):
    def get(self, ref):
        try:
            return super().get(ref)
        except SecretMissing:
            return SecretValue(b"", name=ref.name)


class LyingDescribe(Good):
    def describe(self, ref):
        return SecretInfo(present=True, size=0)


class Leaks(Good):
    def get(self, ref):
        try:
            return super().get(ref)
        except SecretDenied as exc:
            raw = (self.directory / ref.name).read_bytes().decode("latin-1")
            raise SecretDenied(ref, "has " + raw) from exc


class IgnoresCap(Good):
    """Declares a cap and reads the whole file anyway."""

    def _read(self, ref, fd):
        import os

        data = b""
        while chunk := os.read(fd, 65536):
            data += chunk
        return data


class CutsAtCap(Good):
    """Serves the first max_bytes of a larger value instead of refusing it."""

    def _read(self, ref, fd):
        import os

        return os.read(fd, self.max_bytes)


class OneOver(Good):
    """Lets a value one byte over the cap through."""

    def _read(self, ref, fd):
        self.max_bytes += 1
        try:
            return super()._read(ref, fd)
        finally:
            self.max_bytes -= 1


class OpenValue(SecretValue):
    __slots__ = ()

    def __str__(self) -> str:
        return self.reveal()

    __repr__ = __str__


class PrintsValue(Good):
    def get(self, ref):
        return OpenValue(super().get(ref).reveal_bytes(), name=ref.name)


class Careless(Good):
    """Reads the bytes as they are: no line end stripped, no control byte refused."""

    def get(self, ref):
        self._guard(ref)
        path = self.directory / ref.name
        if path.is_dir():
            path = path / ref.key
        try:
            return SecretValue(path.read_bytes(), name=ref.name)
        except FileNotFoundError:
            raise SecretMissing(ref) from None

    def describe(self, ref):
        try:
            return SecretInfo(present=True, size=len(self.get(ref)))
        except SecretMissing as exc:
            return SecretInfo(present=False, reason=exc.reason)


class Stale(Good):
    def get(self, ref):
        cache = self.__dict__.setdefault("_cache", {})
        if ref not in cache:
            cache[ref] = super().get(ref)
        return cache[ref]


class ConstantToken(Good):
    def change_token(self, ref):
        return 1


class HashToken(Good):
    def change_token(self, ref):
        try:
            return hashlib.sha256(self.get(ref).reveal_bytes()).hexdigest()
        except (SecretMissing, SecretDenied):
            return None


class Aliases(Good):
    def get(self, ref):
        short = re.split(r"[-._]", ref.name)[0]
        return super().get(SecretRef(name=short, key=ref.key))


class Loose(Good):
    """Serves an entry whatever its mode: it never looks at who can reach it."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **{**kw, "allow_loose_permissions": True})


class Mixes(Good):
    """Reads the value in two halves, each by opening the path again: a rewrite between them mixes the two."""

    def get(self, ref):
        import time

        got = super().get(ref)
        path = self.directory / ref.name
        if not path.is_file():
            return got
        half = len(got) // 2
        first = path.read_bytes()[:half]
        time.sleep(0.001)
        return SecretValue(first + path.read_bytes()[half:], name=ref.name)


class Hoards(Good):
    """Keeps the last value it served, for itself."""

    def get(self, ref):
        got = super().get(ref)
        self.last_served = got.reveal()
        return got


class NoGuard(FileSecretStore):
    """The file store as it is: it trusts that a ref is a name."""


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(SecretStoreSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (Mangles, "SS-01"),
    (Invents, "SS-02"),
    (LyingDescribe, "SS-03"),
    (Leaks, "SS-04"),
    (PrintsValue, "SS-04"),
    (Careless, "SS-05"),
    (Stale, "SS-06"),
    (ConstantToken, "SS-07"),
    (HashToken, "SS-07"),
    (Aliases, "SS-08"),
    (NoGuard, "SS-09"),
    (Loose, "SS-10"),
    (Mixes, "SS-11"),
    (Hoards, "SS-12"),
    (IgnoresCap, "SS-13"),
    (CutsAtCap, "SS-13"),
    (OneOver, "SS-13"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(SecretStoreConformance):
    plugin_class = Good


def test_good_is_checked_through_a_lambda() -> None:
    """``certify`` hands the kit ``lambda: cls(**params)``: the kit adds the directory it needs through it."""

    def run(cls: type, params: dict):  # the shape of certify's own closure
        return run_invariants(SecretStoreSubject(lambda: cls(**params), "good"))

    rows = run(Good, {})
    assert {i: v for i, _, v, _ in rows} == dict.fromkeys(INVARIANTS, "ok")


FINDINGS = {
    ("file", "SS-09"): (
        "FileSecretStore joins ref.name to its directory without checking the name: a ref built past SecretRef's own "
        "check ('../outside', an absolute path, 'keyed/../../x') is served from outside the store"
    ),
}


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "secret_store")


def _cases():
    for name in _registered():
        for inv_id in INVARIANTS:
            mark = [pytest.mark.xfail(strict=True, reason=FINDINGS[name, inv_id])] if (name, inv_id) in FINDINGS else []
            yield pytest.param(name, inv_id, marks=mark, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_cases()))
def test_registered_store_holds(name: str, inv_id: str) -> None:
    cls = get_registry().resolve_by_type("secret_store", name).load_class()
    (row,) = run_invariants(SecretStoreSubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id} {row[2]}: {row[3]}"
