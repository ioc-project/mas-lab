#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract of the object store: immutable blobs under a content-addressed key.

A store keeps bytes. The key of a blob is the lowercase hex SHA-256 of its bytes: :meth:`ObjectStoreContract.put`
computes it, so putting the same bytes twice is one object and the second put changes nothing (idempotent). A caller
may pass the key it expects; a key that is not the digest of the bytes is refused (:class:`KeyRefused`), never stored.
Because a key names its content, a blob is never overwritten: two writers of the same bytes agree.

The store is bounded: ``max_bytes`` (a parameter) caps what it holds and a put past it raises :class:`StoreFull`
with the bytes used, the cap and the size asked. A store that cannot be reached raises :class:`StoreUnavailable`
(retryable); a key it does not hold raises :class:`ObjectMissing`; a malformed key raises :class:`KeyRefused` (a key is
never used as a path, so ``../x`` cannot leave the store).

``capabilities`` declares what else the store does. ``blobs`` is the contract above. Named references (``refs``) are
the one mutable thing a store keeps: a name (``routing/latest``) that points at the key of a held blob. ``set_ref``
points a name at a held key (an absent key is :class:`ObjectMissing`; the last writer wins), ``get_ref`` answers the key
or ``None``, ``delete_ref`` removes a name and ``list_refs`` gives every name with its key, sorted by name. A reference
is not an owner: deleting a blob leaves the references to it, which then point at a key ``has`` says is gone. A name is
slash-separated segments of ``[A-Za-z0-9._-]`` that do not start with a dot, so it is never a path that leaves the
store (:class:`RefRefused`). Compare-and-set (``cas``) and fencing tokens (``fencing``) are not part of this contract
yet: a store declares them ``False`` and refuses them with :class:`CapabilityUnsupported`; a store that declares
``refs`` ``False`` refuses the reference methods the same way. It never fakes one.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, runtime_checkable

PLUGIN_TYPE = "object_store"

CAPABILITY_NAMES = ("blobs", "refs", "cas", "fencing")

_KEY = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*(?:/[A-Za-z0-9_-][A-Za-z0-9._-]*)*")
MAX_REF_LENGTH = 200


class ObjectStoreError(Exception):
    """A store could not do what it was asked; the base of the errors it raises on purpose."""


class StoreFull(ObjectStoreError):
    """The blob would take the store past its ``max_bytes``: *used* bytes held, *cap*, *needed* bytes asked."""

    def __init__(self, used: int, cap: int, needed: int) -> None:
        self.used, self.cap, self.needed = used, cap, needed
        super().__init__(f"object store full: {used} bytes held, cap {cap}, {needed} more asked")


class StoreUnavailable(ObjectStoreError):
    """The store could not be reached (a disk, a network); trying again may work."""

    retryable = True


class ObjectMissing(ObjectStoreError, KeyError):
    """The store holds no blob under this key."""


class KeyRefused(ObjectStoreError, ValueError):
    """The key is not a SHA-256 digest, or it is not the digest of the bytes put under it."""


class RefRefused(ObjectStoreError, ValueError):
    """The reference name is not slash-separated segments of ``[A-Za-z0-9._-]`` (none starting with a dot)."""


class CapabilityUnsupported(ObjectStoreError, NotImplementedError):
    """The store does not declare this capability (``refs``, ``cas``, ``fencing``) and refuses it."""


@dataclass(frozen=True)
class ObjectInfo:
    key: str
    size: int


def digest_of(data: bytes) -> str:
    """The key of *data*: the lowercase hex SHA-256."""
    return hashlib.sha256(data).hexdigest()


def is_key(key: object) -> bool:
    return isinstance(key, str) and _KEY.fullmatch(key) is not None


def check_key(key: object) -> str:
    """*key* when it is a well-formed key; else :class:`KeyRefused`."""
    if not is_key(key):
        raise KeyRefused(f"{key!r} is not a sha256 hex digest")
    return str(key)


def check_ref(name: object) -> str:
    """*name* when it is a well-formed reference name; else :class:`RefRefused`."""
    if not isinstance(name, str) or len(name) > MAX_REF_LENGTH or _REF.fullmatch(name) is None:
        raise RefRefused(f"{name!r} is not a reference name")
    return name


def keyed(data: bytes, key: str | None) -> str:
    """The key to store *data* under: its digest; a *key* passed in must be that digest."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(f"an object is bytes, not {type(data).__name__}")
    digest = digest_of(bytes(data))
    if key is not None and key != digest:
        raise KeyRefused(f"key {key!r} is not the sha256 of the bytes ({digest})")
    return digest


def new_object_store(ref: Any = None) -> ObjectStoreContract:
    """A store of the ``object_store`` plugin ``ref`` names: a plugin id, or ``{type, params}``; none is the default."""
    from mas.runtime.registry import get_registry
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding

    binding = normalize_plugin_binding(ref, field="store_ref")
    registry = get_registry()
    name = str(binding.get("type") or registry.default_for(PLUGIN_TYPE) or "")
    variant = registry.resolve_by_type(PLUGIN_TYPE, name) if name else None
    if variant is None:
        raise ObjectStoreError(f"no {PLUGIN_TYPE} plugin {name!r} is installed")
    return variant.load_class()(**dict(binding.get("params") or {}))


@runtime_checkable
class ObjectStoreContract(Protocol):
    """What a caller asks of an object store."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]
    CAPABILITIES: ClassVar[Mapping[str, bool]]

    def put(self, data: bytes, key: str | None = None) -> str:
        """Store *data*; its key (the sha256). Idempotent. Raises StoreFull, KeyRefused, StoreUnavailable."""

    def get(self, key: str) -> bytes:
        """The bytes under *key*. Raises ObjectMissing, KeyRefused, StoreUnavailable."""

    def has(self, key: str) -> bool:
        """Whether *key* is held; False for a malformed key. Never raises but StoreUnavailable."""

    def list(self) -> list[ObjectInfo]:
        """Every object held, sorted by key."""

    def delete(self, key: str) -> bool:
        """Remove *key*; True if it was held. Deleting a key that is not held is not an error."""

    def set_ref(self, name: str, key: str) -> None:
        """Point reference *name* at the held blob *key* (``refs``). Raises RefRefused, KeyRefused, ObjectMissing,
        CapabilityUnsupported."""

    def get_ref(self, name: str) -> str | None:
        """The key *name* points at, or None (``refs``). Raises RefRefused, CapabilityUnsupported."""

    def delete_ref(self, name: str) -> bool:
        """Remove *name*; True if it existed (``refs``). Raises RefRefused, CapabilityUnsupported."""

    def list_refs(self) -> dict[str, str]:
        """Every reference and its key, sorted by name (``refs``). Raises CapabilityUnsupported."""
