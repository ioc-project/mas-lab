#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One read-through cache for engine calls, shared by ``llm_cache`` and ``tool_cache``.

:class:`CallCacheLayer` wraps the next call and handles one call kind:

1. Pass through when the kind differs, when both ``allow_read`` and ``allow_write`` are off, or when the
   subclass declines to key the call.
2. On a hit with ``allow_read``, answer with the stored result, tagged ``cache_status: hit``.
3. On a miss with ``allow_read`` and ``raise_on_miss``, refuse (replay-only: nothing reaches the real call).
4. Otherwise call the next layer, tag the return ``miss`` (when reading) and store it when ``allow_write``
   and the subclass agree.

A subclass says how to find the entry, what is worth storing and how to (de)serialise it. The stores are the
content-addressed directory (:class:`DirCacheStore`, safe across processes) and one JSON file
(:class:`JsonFileCacheStore`). Callers pass explicit paths; nothing here reads the environment.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from abc import abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from mas.library.standard.lib.llm.cache import load_cache, persist_cache
from mas.library.standard.lib.stack.call import LayerLifecycle
from mas.runtime.contracts.engine import ainvoke_call
from mas.runtime.layers.call_kinds import call_kind_matches
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn


def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, no insignificant whitespace."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def material_key(material: Any) -> str:
    """Cache key of structured key material."""
    return hashlib.sha256(canonical_json(material).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CacheEntry:
    key: str
    value: Any
    layer: str = ""
    material: Any = None
    created_at: float = 0.0
    path: Path | None = None


class CacheStore(Protocol):
    def get(self, key: str) -> Any | None: ...

    def put(self, key: str, value: Any, *, material: Any = None) -> None: ...

    def entries(self) -> Iterator[CacheEntry]: ...

    def delete(self, key: str) -> bool: ...


class DirCacheStore:
    """One file per entry at ``<root>/<key[:2]>/<key>.json``, written through a temp file and ``os.replace``.

    A reader never sees a partial entry and parallel worker processes share one directory (equal keys converge
    on equal content; the last writer wins). Each entry records its layer and key material for debugging.
    """

    def __init__(self, root: Path | str, *, layer: str = "") -> None:
        self.root = Path(root).expanduser().resolve()
        self.layer = layer

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and "value" in data else None

    def get(self, key: str) -> Any | None:
        data = self._read(self._path(key))
        return None if data is None else data.get("value")

    def put(self, key: str, value: Any, *, material: Any = None) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"key": key, "layer": self.layer, "material": material, "created_at": time.time(), "value": value}
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise

    def entries(self) -> Iterator[CacheEntry]:
        if not self.root.is_dir():
            return
        for path in sorted(self.root.glob("??/*.json")):
            data = self._read(path)
            if data is not None:
                yield CacheEntry(
                    key=str(data.get("key") or path.stem),
                    value=data.get("value"),
                    layer=str(data.get("layer") or ""),
                    material=data.get("material"),
                    created_at=float(data.get("created_at") or 0.0),
                    path=path,
                )

    def delete(self, key: str) -> bool:
        path = self._path(key)
        if not path.is_file():
            return False
        path.unlink(missing_ok=True)
        return True


class JsonFileCacheStore:
    """One JSON object ``{key: value}`` in a single file (the layout ``llm_cache`` started with)."""

    def __init__(self, path: Path | str, *, data: dict[str, Any] | None = None, layer: str = "") -> None:
        self.path = Path(path).expanduser().resolve()
        self.data = data if data is not None else load_cache(self.path)
        self.layer = layer

    def get(self, key: str) -> Any | None:
        return self.data.get(key)

    def put(self, key: str, value: Any, *, material: Any = None) -> None:
        self.data[key] = value  # this layout keeps values only: no material
        persist_cache(self.path, self.data)

    def entries(self) -> Iterator[CacheEntry]:
        for key, value in load_cache(self.path).items():
            yield CacheEntry(key=key, value=value, layer=self.layer, path=self.path)

    def delete(self, key: str) -> bool:
        on_disk = load_cache(self.path)
        if key not in on_disk:
            return False
        on_disk.pop(key)
        self.data.pop(key, None)
        persist_cache(self.path, on_disk)
        return True


def open_cache_store(location: Path | str, *, layer: str = "") -> DirCacheStore | JsonFileCacheStore:
    """A directory (or a path without a ``.json`` suffix) is a directory store; a file is a JSON store."""
    path = Path(location).expanduser()
    if path.is_dir() or (not path.exists() and path.suffix.lower() != ".json"):
        return DirCacheStore(path, layer=layer)
    return JsonFileCacheStore(path, layer=layer)


def hit_tags(layer: str, status: str, ret: EngineIoReturn) -> EngineIoReturn:
    """*ret* tagged with the cache's verdict. Earlier cache events stay in front."""
    events = [*ret.cache_events, {"layer": layer, "status": status}]
    return ret.model_copy(update={"cache_status": status, "cache_layer": layer, "cache_events": events})


class CallCacheLayer(LayerLifecycle):
    """The read-through flow. A subclass sets ``layer`` and the hooks below."""

    #: What a hit and a miss are tagged with (``cache_layer``).
    layer: str = ""
    inner: Any = None
    allow_read: bool = True
    allow_write: bool = True
    raise_on_miss: bool = False

    @abstractmethod
    async def _afind(self, io: InvokeEngineIo) -> tuple[str, Any, Any | None] | None:
        """``(key, material, stored value or None)`` for this call, or ``None`` to bypass the cache."""

    @abstractmethod
    def _cacheable(self, io: InvokeEngineIo, ret: EngineIoReturn, material: Any) -> bool: ...

    @abstractmethod
    def _serialize(self, ret: EngineIoReturn, material: Any, timing: dict[str, float]) -> Any:
        """The stored value. ``timing`` is the real call's ``started_at``, ``ended_at`` and ``elapsed_ms``."""

    @abstractmethod
    def _deserialize(self, value: Any, io: InvokeEngineIo, material: Any) -> EngineIoReturn: ...

    @abstractmethod
    def _put(self, key: str, value: Any, material: Any) -> None: ...

    def _annotate(self, ret: EngineIoReturn, material: Any) -> EngineIoReturn:
        """A live call's return, before it is tagged and stored. Default: unchanged."""
        return ret

    async def _on_hit(self, key: str, value: Any, material: Any) -> None:
        """Called before a hit is answered."""

    def _miss_error(self, key: str, material: Any, io: InvokeEngineIo) -> ClassifiedFailure:
        return ClassifiedFailure(
            f"{self.layer} miss (raise_on_miss=true) for key {key}", failure_class=FailureClass.FATAL, code="CACHE_MISS"
        )

    def _on_strict_miss(self, key: str, material: Any, io: InvokeEngineIo) -> None:
        """Called before a replay-only miss is refused."""

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        if not (self.allow_read or self.allow_write) or not call_kind_matches(io.op, self.call_kinds):
            return await ainvoke_call(self.inner, io)
        found = await self._afind(io)
        if found is None:
            return await ainvoke_call(self.inner, io)
        key, material, stored = found
        if self.allow_read and stored is not None:
            await self._on_hit(key, stored, material)
            return hit_tags(self.layer, "hit", self._deserialize(stored, io, material))
        if self.allow_read and self.raise_on_miss:
            self._on_strict_miss(key, material, io)
            raise self._miss_error(key, material, io)
        started_at = time.time()
        began = time.monotonic()
        ret = await ainvoke_call(self.inner, io)
        timing = {
            "started_at": started_at,
            "ended_at": time.time(),
            "elapsed_ms": round((time.monotonic() - began) * 1000.0, 3),
        }
        ret = self._annotate(ret, material)
        if self.allow_read:
            ret = hit_tags(self.layer, "miss", ret)
        if self.allow_write and self._cacheable(io, ret, material):
            self._put(key, self._serialize(ret, material, timing), material)
        return ret
