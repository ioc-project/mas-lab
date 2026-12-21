#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The object store conformance kit.

An object store keeps immutable blobs under the SHA-256 of their bytes. Putting the same bytes twice is one object,
a key that is not the digest of the bytes is refused, a malformed key is never used as a path, a store that has a cap
says ``StoreFull`` and keeps what it held, and a capability it does not declare (references, compare-and-set, fencing)
is refused, never faked. A store that keeps named references (``refs``) points a name at a held blob, answers the key
it was last given, lists them sorted, and refuses a name that could leave the store. Run the kit from the command line,
``mas-ctl verify --plugin object_store standard``, or in pytest::

    class TestMyStore(ObjectStoreConformance):
        plugin_class = MyStore
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import jsonschema
from mas.runtime.contracts.object_store import (
    CAPABILITY_NAMES,
    CapabilityUnsupported,
    KeyRefused,
    ObjectInfo,
    ObjectMissing,
    RefRefused,
    StoreFull,
    check_ref,
)
from mas.testkit.contracts.base import (
    Conformance,
    Kit,
    make_registry,
    params_examples,
    params_valid,
    refuses_unknown_param,
)

INVARIANTS, invariant = make_registry()

_BLOBS = (b"", b"a", b"kit blob \x00\xff\n", "é中".encode(), bytes(range(256)) * 4)
_BAD_REFS = ("", "../x", "/a", "a/", "a//b", ".hidden", "a/../b", "a/.", "a b", "a\x00b", "x" * 201, None, 7)
_BAD_KEYS = ("", "../x", "a/b", "A" * 64, "0" * 63, "0" * 65, "g" * 64, " " + "0" * 63, None, 7)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class ObjectStoreSubject:
    cls: Callable[[], Any]
    name: str
    params: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self._root = tempfile.mkdtemp(prefix="mas-kit-object-store-")
        weakref.finalize(self, shutil.rmtree, self._root, True)
        self._n = 0

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        return params_examples(self.schema(), self.params)

    def build(self, params: Mapping[str, Any], **more: Any) -> Any:
        """A new, empty store; a ``path`` parameter is pointed at a fresh folder of the kit's own."""
        spec = {**params, **more}
        if "path" in spec:
            self._n += 1
            spec["path"] = f"{self._root}/store-{self._n}"
        return self.cls().from_spec(spec)

    def can_cap(self) -> bool:
        return "max_bytes" in (self.schema().get("properties") or {})


@invariant(
    "OS-01", "It declares a valid JSON Schema for an object, its examples fit, and it declares its capabilities."
)
def _declares(s: ObjectStoreSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert params_valid(schema, params), f"its own example {params} is refused by its PARAMS_SCHEMA"
        caps = s.build(params).CAPABILITIES
        assert set(caps) == set(CAPABILITY_NAMES), f"CAPABILITIES names {sorted(caps)}, not {sorted(CAPABILITY_NAMES)}"
        assert all(isinstance(v, bool) for v in caps.values()), "a capability is not a plain bool"
        assert caps["blobs"] is True, "an object store that does not keep blobs"


invariant("OS-02", "The schema refuses a parameter the store does not read, so a misspelled one is never ignored.")(
    refuses_unknown_param
)


@invariant("OS-03", "put() answers the sha256 of the bytes and get() gives the same bytes back, whatever they are.")
def _round_trip(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        for data in _BLOBS:
            key = store.put(data)
            assert key == _digest(data), f"put({data[:8]!r}...) answered {key!r}, not the sha256 of the bytes"
            assert store.get(key) == data, f"get({key[:8]}...) did not give back what was put"
            assert store.has(key) is True, "a key that was put is not held"


@invariant("OS-04", "put() is idempotent: the same bytes twice are one object, with the same key.")
def _idempotent(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        first = store.put(b"kit twice")
        second = store.put(b"kit twice")
        third = store.put(b"kit twice", key=first)
        assert first == second == third, "the same bytes got two keys"
        assert store.list() == [ObjectInfo(first, len(b"kit twice"))], "the same bytes were stored twice"


@invariant("OS-05", "A key that is not the sha256 of the bytes is refused with KeyRefused and nothing is stored.")
def _key_is_digest(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        wrong = _digest(b"other bytes")
        try:
            store.put(b"kit bytes", key=wrong)
        except KeyRefused:
            pass
        else:
            raise AssertionError("bytes were stored under a key that is not their digest")
        assert not store.has(wrong) and not store.list(), "a refused put left something behind"


@invariant("OS-06", "A malformed key is refused (get, delete, put) or not held (has), and never reaches the disk.")
def _bad_keys(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        store.put(b"kit neighbour")
        for bad in _BAD_KEYS:
            assert store.has(bad) is False, f"has({bad!r}) did not answer False"
            for name, call in (("get", store.get), ("delete", store.delete)):
                try:
                    call(bad)
                except KeyRefused:
                    pass
                except Exception as exc:
                    raise AssertionError(f"{name}({bad!r}) raised {type(exc).__name__}, not KeyRefused") from exc
                else:
                    raise AssertionError(f"{name}({bad!r}) answered instead of refusing the key")
            if bad is None:
                continue  # no key: the digest is used
            try:
                store.put(b"kit bytes", key=bad)
            except KeyRefused:
                pass
            else:
                raise AssertionError(f"put with the key {bad!r} was accepted")
        assert [i.size for i in store.list()] == [len(b"kit neighbour")], "a refused key changed what is held"


@invariant("OS-07", "get() of an absent key says ObjectMissing; delete() is idempotent and removes the object.")
def _missing_and_delete(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        ghost = _digest(b"no such object")
        try:
            store.get(ghost)
        except ObjectMissing:
            pass
        else:
            raise AssertionError("get() of an absent key answered")
        assert store.has(ghost) is False
        assert store.delete(ghost) is False, "delete() of an absent key did not answer False"
        key = store.put(b"kit delete me")
        assert store.delete(key) is True, "delete() of a held key did not answer True"
        assert store.has(key) is False and not store.list(), "a deleted object is still held"
        assert store.delete(key) is False, "deleting twice did not answer False the second time"
        try:
            store.get(key)
        except ObjectMissing:
            pass
        else:
            raise AssertionError("a deleted object can be read")
        assert store.put(b"kit delete me") == key and store.get(key) == b"kit delete me", (
            "a deleted blob cannot be put back"
        )


@invariant("OS-08", "list() gives every object once, as ObjectInfo(key, size), sorted by key.")
def _list(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        assert store.list() == [], "a new store is not empty"
        for data in (b"kit c", b"kit a", b"kit bb", b"kit a"):
            store.put(data)
        listed = store.list()
        assert all(isinstance(i, ObjectInfo) for i in listed), "list() does not answer ObjectInfo"
        assert [i.key for i in listed] == sorted({_digest(b) for b in (b"kit c", b"kit a", b"kit bb")}), (
            "list() is not every object once, sorted by key"
        )
        assert {i.key: i.size for i in listed} == {_digest(b): len(b) for b in (b"kit c", b"kit a", b"kit bb")}


@invariant(
    "OS-09",
    "A store with a cap raises StoreFull past it, with the bytes held, the cap and the size, and keeps what it held.",
)
def _bounded(s: ObjectStoreSubject) -> None:
    if not s.can_cap():
        return
    for params in s.examples():
        store = s.build(params, max_bytes=20)
        key = store.put(b"x" * 12)
        try:
            store.put(b"y" * 12)
        except StoreFull as full:
            assert (full.used, full.cap, full.needed) == (12, 20, 12), (
                f"StoreFull says used={full.used} cap={full.cap} needed={full.needed}, not 12, 20, 12"
            )
        else:
            raise AssertionError("a put past max_bytes was accepted")
        assert [i.key for i in store.list()] == [key] and store.get(key) == b"x" * 12, "a refused put changed the store"
        assert store.put(b"x" * 12) == key, "putting held bytes again is refused by a full store"
        store.delete(key)
        assert store.put(b"y" * 12), "deleting did not free the room"


@invariant("OS-10", "A capability it does not declare (refs, cas, fencing) is refused, never faked.")
def _honest(s: ObjectStoreSubject) -> None:
    asked = {
        "refs": ("set_ref", ("kit/latest", _digest(b"x"))),
        "cas": ("compare_and_set", ("kit/latest", None, _digest(b"x"))),
        "fencing": ("fence", (1,)),
    }
    for params in s.examples():
        store = s.build(params)
        for cap, (method, args) in asked.items():
            if store.CAPABILITIES.get(cap):
                continue
            fn = getattr(store, method, None)
            if fn is None:
                assert cap != "refs", "the contract has set_ref and the store has none"
                continue
            try:
                fn(*args)
            except CapabilityUnsupported:
                continue
            except Exception as exc:
                raise AssertionError(f"{method}() of an undeclared {cap} raised {type(exc).__name__}") from exc
            raise AssertionError(f"it declares {cap}: false and {method}() worked")


@invariant("OS-11", "The store keeps its own copy: changing the bytes after put() changes nothing it holds.")
def _copy(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        buffer = bytearray(b"kit buffer")
        key = store.put(buffer)
        buffer[:3] = b"XXX"
        assert store.get(key) == b"kit buffer", "the store holds the caller's buffer"
        assert key == _digest(b"kit buffer")


@invariant(
    "OS-12",
    "References: set_ref points a name at a held key, get_ref answers the last key given or None, list_refs is sorted "
    "and delete_ref is idempotent; an unheld key is ObjectMissing and changes nothing; a reference "
    "does not own its blob.",
)
def _refs(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        if not store.CAPABILITIES.get("refs"):
            continue
        first, second = store.put(b"kit one"), store.put(b"kit two")
        assert store.get_ref("kit/latest") is None and store.list_refs() == {}, "a new store holds a reference"
        store.set_ref("kit/latest", first)
        assert store.get_ref("kit/latest") == first, "get_ref did not answer the key given to set_ref"
        store.set_ref("kit/latest", second)
        assert store.get_ref("kit/latest") == second, "the last set_ref did not win"
        store.set_ref("kit.a-b_c", first)
        assert store.list_refs() == {"kit.a-b_c": first, "kit/latest": second}, "list_refs is not every ref, by name"
        try:
            store.set_ref("kit/ghost", _digest(b"no such object"))
        except ObjectMissing:
            pass
        else:
            raise AssertionError("a reference was set to a key the store does not hold")
        assert store.get_ref("kit/ghost") is None, "a refused set_ref left a reference"
        assert store.delete(second) is True and store.get_ref("kit/latest") == second, (
            "deleting a blob removed a reference to it (a reference does not own its blob)"
        )
        assert store.delete_ref("kit/latest") is True and store.get_ref("kit/latest") is None
        assert store.delete_ref("kit/latest") is False, (
            "deleting a reference twice did not answer False the second time"
        )
        assert list(store.list_refs()) == ["kit.a-b_c"], "delete_ref removed another reference"


@invariant(
    "OS-13",
    "A reference name that could leave the store (a path, empty, too long, not text) is refused, whatever the call.",
)
def _bad_refs(s: ObjectStoreSubject) -> None:
    for params in s.examples():
        store = s.build(params)
        if not store.CAPABILITIES.get("refs"):
            continue
        key = store.put(b"kit neighbour")
        for bad in _BAD_REFS:
            for name, call in (
                ("set_ref", lambda b=bad, st=store, k=key: st.set_ref(b, k)),
                ("get_ref", lambda b=bad, st=store: st.get_ref(b)),
                ("delete_ref", lambda b=bad, st=store: st.delete_ref(b)),
            ):
                try:
                    call()
                except RefRefused:
                    pass
                except Exception as exc:
                    raise AssertionError(f"{name}({bad!r}) raised {type(exc).__name__}, not RefRefused") from exc
                else:
                    raise AssertionError(f"{name}({bad!r}) answered instead of refusing the name")
        assert store.list_refs() == {}, "a refused reference name left a reference"


class DictObjectStore:
    """A store in a dict: what a test uses to pin a store's answers. It is the kit's reference."""

    PARAMS_SCHEMA = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"max_bytes": {"type": "integer", "minimum": 1}},
        "examples": [{}],
    }
    CAPABILITIES = {"blobs": True, "refs": True, "cas": False, "fencing": False}

    def __init__(self, max_bytes: int | None = None) -> None:
        self.max_bytes = max_bytes
        self.blobs: dict[str, bytes] = {}
        self.refs: dict[str, str] = {}

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> DictObjectStore:
        return cls(params.get("max_bytes"))

    def put(self, data: bytes, key: str | None = None) -> str:
        digest = _digest(bytes(data))
        if key is not None and key != digest:
            raise KeyRefused(key)
        used = sum(map(len, self.blobs.values()))
        if digest not in self.blobs:
            if self.max_bytes is not None and used + len(data) > self.max_bytes:
                raise StoreFull(used, self.max_bytes, len(data))
            self.blobs[digest] = bytes(data)
        return digest

    def get(self, key: str) -> bytes:
        self._check(key)
        if key not in self.blobs:
            raise ObjectMissing(key)
        return self.blobs[key]

    def has(self, key: str) -> bool:
        return key in self.blobs

    def list(self) -> list[ObjectInfo]:
        return [ObjectInfo(k, len(v)) for k, v in sorted(self.blobs.items())]

    def delete(self, key: str) -> bool:
        self._check(key)
        return self.blobs.pop(key, None) is not None

    def set_ref(self, name: str, key: str) -> None:
        check_ref(name)
        self._check(key)
        if key not in self.blobs:
            raise ObjectMissing(key)
        self.refs[name] = key

    def get_ref(self, name: str) -> str | None:
        return self.refs.get(check_ref(name))

    def delete_ref(self, name: str) -> bool:
        return self.refs.pop(check_ref(name), None) is not None

    def list_refs(self) -> dict[str, str]:
        return dict(sorted(self.refs.items()))

    @staticmethod
    def _check(key: object) -> None:
        if not (isinstance(key, str) and len(key) == 64 and all(c in "0123456789abcdef" for c in key)):
            raise KeyRefused(repr(key))


def subject_for(cls: type, plugin_name: str, params: dict) -> ObjectStoreSubject:
    return ObjectStoreSubject(lambda: cls, plugin_name, params or None)


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class ObjectStoreConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> ObjectStoreSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return ObjectStoreSubject(lambda: cls, self.plugin_name or cls.__name__)
