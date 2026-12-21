#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Telemetry channel: an in-process, ordered, replayable feed per run (no copy on disk)."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import defaultdict, deque
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Literal, Protocol

from mas.lab.benchmark.pipeline.digest import rolling_digest

logger = logging.getLogger(__name__)

OverflowPolicy = Literal["block", "drop-newest"]

_current_channel: ContextVar["TelemetryChannel | None"] = ContextVar("mas_pipeline_channel", default=None)
_current_stream_id: ContextVar[str | None] = ContextVar("mas_pipeline_stream_id", default=None)
_PROCESS: "TelemetryChannel | None" = None


@dataclass(frozen=True)
class StreamFrame:
    stream_id: str
    offset: int
    digest: str
    kind: str
    body: dict[str, Any]
    first_offset: int = 0
    n: int = 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "stream_id": self.stream_id,
            "offset": self.offset,
            "digest": self.digest,
            "kind": self.kind,
            "body": self.body,
            "first_offset": self.first_offset,
            "n": self.n,
        }


class TelemetryChannel(Protocol):
    async def publish(self, stream_id: str, record: dict[str, Any]) -> int: ...

    def publish_sync(self, stream_id: str, record: dict[str, Any]) -> int: ...

    def publish_frame_sync(self, stream_id: str, record: dict[str, Any]) -> StreamFrame: ...

    def subscribe(
        self,
        selector: str | None = None,
        *,
        from_offset: int | str | dict[str, int] = 0,
        filter: Callable[[StreamFrame], bool] | None = None,
        overflow: OverflowPolicy = "block",
        bound: int = 1024,
    ) -> AsyncIterator[StreamFrame]: ...

    def subscribe_batches(
        self,
        selector: str | None = None,
        *,
        from_offset: int | str | dict[str, int] = 0,
        filter: Callable[[StreamFrame], bool] | None = None,
        overflow: OverflowPolicy = "block",
        bound: int = 1024,
    ) -> AsyncIterator[list[StreamFrame]]: ...

    async def seal(self, stream_id: str) -> str: ...

    def seal_sync(self, stream_id: str) -> str: ...

    def close(self) -> None: ...

    def is_sealed(self, stream_id: str) -> bool: ...

    def replay(self, stream_id: str) -> list[StreamFrame]: ...

    def final_digest(self, stream_id: str) -> str | None: ...

    def reopen(self, stream_id: str) -> bool: ...


@dataclass
class _StreamState:
    records: list[StreamFrame] = field(default_factory=list)
    digest: str = ""
    sealed: bool = False
    waiters: list[asyncio.Event] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


class InprocChannel:
    """Thread-safe in-process channel. Producers may be sync (MAS worker threads)."""

    #: Sealed streams kept in memory for late readers; older ones are released
    #: (their final digest is kept). A long-lived worker otherwise keeps every
    #: frame of every run it ever served.
    MAX_SEALED_STREAMS = 8

    def __init__(self) -> None:
        self._streams: dict[str, _StreamState] = defaultdict(_StreamState)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._bound = 1 << 20
        self._sealed_order: deque[str] = deque()
        self._released: dict[str, str] = {}

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop or asyncio.get_event_loop()

    def _state(self, stream_id: str) -> _StreamState:
        return self._streams[stream_id]

    def publish_frame_sync(self, stream_id: str, record: dict[str, Any]) -> StreamFrame:
        body = dict(record)
        kind = str(body.get("kind") or "record")
        state = self._state(stream_id)
        with state.lock:
            if state.sealed:
                raise RuntimeError(f"stream {stream_id} is sealed")
            offset = len(state.records)
            digest = rolling_digest(state.digest, body)
            frame = StreamFrame(
                stream_id=stream_id,
                offset=offset,
                digest=digest,
                kind=kind,
                body=body,
                first_offset=offset,
                n=1,
            )
            state.records.append(frame)
            state.digest = digest
            waiters = list(state.waiters)
        self._wake(waiters)
        return frame

    def publish_sync(self, stream_id: str, record: dict[str, Any]) -> int:
        return self.publish_frame_sync(stream_id, record).offset

    async def publish(self, stream_id: str, record: dict[str, Any]) -> int:
        return self.publish_sync(stream_id, record)

    def _wake(self, waiters: list[asyncio.Event]) -> None:
        loop = self._loop
        for event in waiters:
            try:
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(event.set)
                else:
                    event.set()
            except Exception:
                logger.debug("channel wake failed", exc_info=True)

    def subscribe(
        self,
        selector: str | None = None,
        *,
        from_offset: int | str | dict[str, int] = 0,
        filter: Callable[[StreamFrame], bool] | None = None,
        overflow: OverflowPolicy = "block",
        bound: int = 1024,
    ) -> AsyncIterator[StreamFrame]:
        stream_id = selector or ""
        start = 0
        if isinstance(from_offset, int):
            start = from_offset
        elif from_offset == "live":
            state = self._state(stream_id)
            with state.lock:
                start = len(state.records)
        elif isinstance(from_offset, dict):
            start = int(from_offset.get(stream_id, 0))
        return self._iter_stream(stream_id, start, filter, overflow, bound)

    def subscribe_batches(
        self,
        selector: str | None = None,
        *,
        from_offset: int | str | dict[str, int] = 0,
        filter: Callable[[StreamFrame], bool] | None = None,
        overflow: OverflowPolicy = "block",
        bound: int = 1024,
    ) -> AsyncIterator[list[StreamFrame]]:
        stream_id = selector or ""
        start = 0
        if isinstance(from_offset, int):
            start = from_offset
        elif from_offset == "live":
            state = self._state(stream_id)
            with state.lock:
                start = len(state.records)
        elif isinstance(from_offset, dict):
            start = int(from_offset.get(stream_id, 0))
        return self._iter_batches(stream_id, start, filter, overflow, bound)

    async def _iter_batches(
        self,
        stream_id: str,
        start: int,
        filt: Callable[[StreamFrame], bool] | None,
        overflow: OverflowPolicy,
        bound: int,
    ) -> AsyncIterator[list[StreamFrame]]:
        state = self._state(stream_id)
        cursor = start
        while True:
            available: list[StreamFrame] = []
            sealed = False
            with state.lock:
                if cursor < len(state.records):
                    available = state.records[cursor:]
                    cursor = len(state.records)
                sealed = state.sealed and cursor >= len(state.records)
                if not available and not sealed:
                    event = asyncio.Event()
                    state.waiters.append(event)
                else:
                    event = None
            out: list[StreamFrame] = []
            for frame in available:
                if filt is not None and not filt(frame):
                    continue
                if overflow == "drop-newest" and len(out) >= bound:
                    continue
                out.append(frame)
            if out:
                yield out
            if sealed:
                return
            if event is not None:
                await event.wait()
                with state.lock:
                    if event in state.waiters:
                        state.waiters.remove(event)

    async def _iter_stream(
        self,
        stream_id: str,
        start: int,
        filt: Callable[[StreamFrame], bool] | None,
        overflow: OverflowPolicy,
        bound: int,
    ) -> AsyncIterator[StreamFrame]:
        async for batch in self._iter_batches(stream_id, start, filt, overflow, bound):
            for frame in batch:
                yield frame

    def is_sealed(self, stream_id: str) -> bool:
        state = self._streams.get(stream_id)
        if state is None:
            return stream_id in self._released
        with state.lock:
            return bool(state.sealed)

    def reopen(self, stream_id: str) -> bool:
        """Start a sealed stream over: a rerun of the same run key in one process.

        Records and digest are dropped; subscribers waiting on the stream stay attached and are
        woken. False when the stream was not sealed (nothing to do).
        """
        state = self._streams.get(stream_id)
        if state is None:
            self._released.pop(stream_id, None)
            return False
        with state.lock:
            if not state.sealed:
                return False
            state.records.clear()
            state.digest = ""
            state.sealed = False
            waiters = list(state.waiters)
        self._wake(waiters)
        return True

    def seal_sync(self, stream_id: str) -> str:
        state = self._state(stream_id)
        with state.lock:
            state.sealed = True
            digest = state.digest
            waiters = list(state.waiters)
        self._wake(waiters)
        self._sealed_order.append(stream_id)
        self._release_old_streams()
        return digest

    def _release_old_streams(self) -> None:
        while len(self._sealed_order) > self.MAX_SEALED_STREAMS:
            old = self._sealed_order.popleft()
            state = self._streams.get(old)
            if state is None:
                continue
            with state.lock:
                if state.waiters:
                    self._sealed_order.append(old)
                    return
                if not state.sealed:  # reopened for a rerun: keep it
                    continue
                self._released[old] = state.digest
            self._streams.pop(old, None)

    async def seal(self, stream_id: str) -> str:
        return self.seal_sync(stream_id)

    def close(self) -> None:
        return

    def final_digest(self, stream_id: str) -> str | None:
        state = self._streams.get(stream_id)
        if state is None:
            return self._released.get(stream_id)
        with state.lock:
            if not state.sealed:
                return None
            return state.digest

    def replay(self, stream_id: str) -> list[StreamFrame]:
        state = self._streams.get(stream_id)
        if state is None:
            return []
        with state.lock:
            return list(state.records)


def native_body(frame: StreamFrame | dict[str, Any]) -> dict[str, Any]:
    """Unwrap a channel frame (or raw dict) to the native record body."""
    body = frame.body if isinstance(frame, StreamFrame) else frame
    if not isinstance(body, dict):
        return {}
    inner = body.get("record")
    if isinstance(inner, dict) and "kind" not in body:
        return inner
    return body


def install_channel() -> TelemetryChannel:
    """Install the process-wide channel if one is not already bound."""
    existing = get_channel()
    if existing is not None:
        return existing
    channel = make_channel()
    try:
        channel.bind_loop(asyncio.get_event_loop())
    except Exception:
        logger.debug("channel loop bind skipped", exc_info=True)
    set_channel(channel)
    return channel


def get_channel() -> TelemetryChannel | None:
    return _current_channel.get() or _PROCESS


def set_channel(channel: TelemetryChannel | None) -> Token:
    global _PROCESS
    _PROCESS = channel
    return _current_channel.set(channel)


def reset_channel(token: Token) -> None:
    """Undo ``set_channel``. The process-wide fallback follows this context."""
    global _PROCESS
    outgoing = _current_channel.get()
    _current_channel.reset(token)
    if _PROCESS is outgoing:
        _PROCESS = _current_channel.get()


def get_stream_id() -> str | None:
    return _current_stream_id.get()


def set_stream_id(stream_id: str | None) -> Token:
    return _current_stream_id.set(stream_id)


def reset_stream_id(token: Token) -> None:
    _current_stream_id.reset(token)


def make_channel() -> InprocChannel:
    return InprocChannel()
