#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An object store on a directory: one file per blob, named by its sha256 key."""

from __future__ import annotations

import os
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from mas.runtime.contracts.object_store import (
    ObjectInfo,
    ObjectMissing,
    StoreFull,
    StoreUnavailable,
    check_key,
    check_ref,
    is_key,
    keyed,
)

PARAMS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["path"],
    "properties": {"path": {"type": "string", "minLength": 1}, "max_bytes": {"type": "integer", "minimum": 1}},
    "examples": [{"path": "objects"}, {"path": "objects", "max_bytes": 1048576}],
}

_SUFFIX = ".blob"
_REFS = "refs"
_REF_SUFFIX = ".ref"


def _write(path: Path, data: bytes) -> None:
    """*data* at *path* (its folder made), through a temp file renamed over it, so a reader sees all or nothing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class FilesystemObjectStore:
    """Blobs as ``<path>/<sha256>.blob`` and references as ``<path>/refs/<name>.ref`` holding the key (a ``/`` of the
    name is written ``%``, which no name contains), each written through a temp file so a reader never sees a part."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = PARAMS_SCHEMA
    CAPABILITIES: ClassVar[Mapping[str, bool]] = {"blobs": True, "refs": True, "cas": False, "fencing": False}

    def __init__(self, path: str | Path, max_bytes: int | None = None) -> None:
        self.directory = Path(path)
        self.max_bytes = max_bytes

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> FilesystemObjectStore:
        return cls(params["path"], max_bytes=params.get("max_bytes"))

    def _file(self, key: str) -> Path:
        return self.directory / f"{check_key(key)}{_SUFFIX}"

    def used(self) -> int:
        return sum(info.size for info in self.list())

    def put(self, data: bytes, key: str | None = None) -> str:
        key = keyed(data, key)
        path = self._file(key)
        try:
            if path.is_file():
                return key
            if self.max_bytes is not None:
                used = self.used()
                if used + len(data) > self.max_bytes:
                    raise StoreFull(used, self.max_bytes, len(data))
            _write(path, data)
        except OSError as exc:
            raise StoreUnavailable(f"{self.directory}: {exc}") from exc
        return key

    def get(self, key: str) -> bytes:
        path = self._file(key)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise ObjectMissing(key) from None
        except OSError as exc:
            raise StoreUnavailable(f"{path}: {exc}") from exc

    def has(self, key: str) -> bool:
        try:
            return is_key(key) and self._file(key).is_file()
        except OSError as exc:
            raise StoreUnavailable(f"{self.directory}: {exc}") from exc

    def list(self) -> list[ObjectInfo]:
        out: list[ObjectInfo] = []
        try:
            files = sorted(self.directory.glob(f"*{_SUFFIX}"))
            for path in files:
                key = path.name[: -len(_SUFFIX)]
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    continue  # deleted since the listing began
                if is_key(key):
                    out.append(ObjectInfo(key, size))
        except OSError as exc:
            raise StoreUnavailable(f"{self.directory}: {exc}") from exc
        return out

    def delete(self, key: str) -> bool:
        path = self._file(key)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise StoreUnavailable(f"{path}: {exc}") from exc
        return True

    def _ref_file(self, name: str) -> Path:
        return self.directory / _REFS / f"{check_ref(name).replace('/', '%')}{_REF_SUFFIX}"

    def set_ref(self, name: str, key: str) -> None:
        path = self._ref_file(name)
        if not self.has(check_key(key)):
            raise ObjectMissing(key)
        try:
            _write(path, key.encode("ascii"))
        except OSError as exc:
            raise StoreUnavailable(f"{path}: {exc}") from exc

    def get_ref(self, name: str) -> str | None:
        path = self._ref_file(name)
        try:
            return path.read_text(encoding="ascii")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StoreUnavailable(f"{path}: {exc}") from exc

    def delete_ref(self, name: str) -> bool:
        path = self._ref_file(name)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise StoreUnavailable(f"{path}: {exc}") from exc
        return True

    def list_refs(self) -> dict[str, str]:
        out: dict[str, str] = {}
        try:
            for path in sorted((self.directory / _REFS).glob(f"*{_REF_SUFFIX}")):
                try:
                    out[path.name[: -len(_REF_SUFFIX)].replace("%", "/")] = path.read_text(encoding="ascii")
                except FileNotFoundError:
                    continue  # deleted since the listing began
        except OSError as exc:
            raise StoreUnavailable(f"{self.directory}: {exc}") from exc
        return dict(sorted(out.items()))
