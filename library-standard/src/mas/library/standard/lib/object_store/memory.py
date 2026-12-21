#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The default object store: blobs held in a dict, lost with the process."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any, ClassVar

from mas.runtime.contracts.object_store import (
    ObjectInfo,
    ObjectMissing,
    StoreFull,
    check_key,
    check_ref,
    is_key,
    keyed,
)

PARAMS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"max_bytes": {"type": "integer", "minimum": 1}},
    "examples": [{}, {"max_bytes": 1048576}],
}


class MemoryObjectStore:
    """Blobs by sha256 key in memory, and the references that point at them; ``max_bytes`` caps the blobs."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = PARAMS_SCHEMA
    CAPABILITIES: ClassVar[Mapping[str, bool]] = {"blobs": True, "refs": True, "cas": False, "fencing": False}

    def __init__(self, max_bytes: int | None = None) -> None:
        self.max_bytes = max_bytes
        self._blobs: dict[str, bytes] = {}
        self._used = 0
        self._refs: dict[str, str] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_spec(cls, params: Mapping[str, Any] | None = None) -> MemoryObjectStore:
        return cls(max_bytes=(params or {}).get("max_bytes"))

    def put(self, data: bytes, key: str | None = None) -> str:
        key = keyed(data, key)
        with self._lock:
            if key in self._blobs:
                return key
            if self.max_bytes is not None and self._used + len(data) > self.max_bytes:
                raise StoreFull(self._used, self.max_bytes, len(data))
            self._blobs[key] = bytes(data)
            self._used += len(data)
        return key

    def get(self, key: str) -> bytes:
        with self._lock:
            try:
                return self._blobs[check_key(key)]
            except KeyError:
                raise ObjectMissing(key) from None

    def has(self, key: str) -> bool:
        with self._lock:
            return is_key(key) and key in self._blobs

    def list(self) -> list[ObjectInfo]:
        with self._lock:
            return [ObjectInfo(k, len(v)) for k, v in sorted(self._blobs.items())]

    def delete(self, key: str) -> bool:
        with self._lock:
            blob = self._blobs.pop(check_key(key), None)
            if blob is None:
                return False
            self._used -= len(blob)
            return True

    def set_ref(self, name: str, key: str) -> None:
        check_ref(name)
        with self._lock:
            if check_key(key) not in self._blobs:
                raise ObjectMissing(key)
            self._refs[name] = key

    def get_ref(self, name: str) -> str | None:
        check_ref(name)
        with self._lock:
            return self._refs.get(name)

    def delete_ref(self, name: str) -> bool:
        check_ref(name)
        with self._lock:
            return self._refs.pop(name, None) is not None

    def list_refs(self) -> dict[str, str]:
        with self._lock:
            return dict(sorted(self._refs.items()))
