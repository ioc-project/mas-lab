#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Trace files: write them small, read them back whole.

Two things make a trace file small, and a reader sees neither:

* **Each large value is written once.** A prompt grows by a few messages per
  LLM call, but every call writes the whole prompt again, several times. A value
  of ``BLOB_MIN`` characters or more (a string, a dict, or an element of a list)
  is written in full the first time, as ``{"$mas.blob": <digest>, "v": <value>}``.
  Later, the same value is ``{"$mas.ref": <digest>}``. A string that is the
  canonical JSON of the record's own ``messages`` is not written at all:
  ``{"$mas.derive": "messages"}``. Digests are global to the file, so lines from
  two writers on one path still resolve.
* **The file is zstd.** Whole frames, one per flush, so two writers on one path
  never interleave inside a frame. A reader tells zstd from plain text by the
  first four bytes, so the file keeps its name and old plain files still open.

Read with :func:`open_trace`, :func:`read_events` or :func:`read_trace_text`;
they resolve the references, so the records are the ones that were written.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TextIO

import zstandard
from mas.runtime.aio import new_thread

logger = logging.getLogger(__name__)

BLOB_MIN = 256
LIST_MIN = 1024
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
DEFAULT_LEVEL = 3
_FLUSH_BYTES = 256 * 1024
_FLUSH_SECONDS = 0.5
_DERIVED = ("state_in_content", "state_out_content", "input", "output")


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _digest(value: object) -> str:
    return hashlib.blake2b(canonical_json(value).encode("utf-8"), digest_size=12).hexdigest()


def _big(value: object) -> bool:
    if isinstance(value, str):
        return len(value) >= BLOB_MIN
    return isinstance(value, dict) and len(canonical_json(value)) >= BLOB_MIN


class BlobPacker:
    """Turns a record into its small form. One per file writer; not thread-safe on its own."""

    def __init__(self) -> None:
        self._seen: set[str] = set()
        self._last: dict[tuple[str, str], tuple[str, list]] = {}

    def _list(self, key: str, agent: str, items: list) -> Any:
        """A long list once; the next one that only appends to it as the old list plus the new tail."""
        if len(canonical_json(items)) < LIST_MIN:
            return [self._one(v) for v in items]
        digest = _digest(items)
        if digest in self._seen:
            return {"$mas.ref": digest}
        self._seen.add(digest)
        prev = self._last.get((agent, key))
        self._last[(agent, key)] = (digest, items)
        if prev and len(items) > len(prev[1]) and items[: len(prev[1])] == prev[1]:
            tail = [self._one(v) for v in items[len(prev[1]) :]]
            return {"$mas.blob": digest, "v": {"$mas.cat": [{"$mas.ref": prev[0]}, tail]}}
        return {"$mas.blob": digest, "v": [self._one(v) for v in items]}

    def _one(self, value: Any) -> Any:
        if not _big(value):
            return value
        digest = _digest(value)
        if digest in self._seen:
            return {"$mas.ref": digest}
        self._seen.add(digest)
        return {"$mas.blob": digest, "v": value}

    def pack(self, record: dict) -> dict:
        out: dict = {}
        messages = record.get("messages")
        derived = canonical_json(json.loads(json.dumps(messages, default=str))) if isinstance(messages, list) else ""
        for key, value in record.items():
            if isinstance(value, list):
                out[key] = self._list(key, str(record.get("agent_id") or ""), value)
            elif key in _DERIVED and derived and value == derived and len(derived) >= BLOB_MIN:
                self._seen.add(_digest(derived))
                out[key] = {"$mas.derive": "messages"}
            else:
                out[key] = self._one(value)
        return out


def _derives(value: object) -> bool:
    return isinstance(value, dict) and set(value) == {"$mas.derive"}


class BlobResolver:
    """Puts the large values back. Feed it lines in file order."""

    def __init__(self) -> None:
        self._blobs: dict[str, Any] = {}

    def _walk(self, value: Any) -> Any:
        if isinstance(value, dict):
            if "$mas.blob" in value and "v" in value:
                inner = self._walk(value["v"])
                self._blobs[value["$mas.blob"]] = inner
                return inner
            if set(value) == {"$mas.cat"}:
                return [item for part in value["$mas.cat"] for item in self._walk(part)]
            if "$mas.ref" in value and len(value) == 1:
                try:
                    return self._blobs[value["$mas.ref"]]
                except KeyError:
                    raise ValueError(f"trace refers to a value it never wrote: {value['$mas.ref']}") from None
            out = {k: (v if _derives(v) else self._walk(v)) for k, v in value.items()}
            for key, v in out.items():
                if _derives(v):
                    text = canonical_json(out.get(v["$mas.derive"]))
                    self._blobs[_digest(text)] = text
                    out[key] = text
            return out
        if isinstance(value, list):
            return [self._walk(v) for v in value]
        return value

    def line(self, text: str) -> str:
        """The line as it was before packing. Lines with no reference pass through unparsed."""
        if '"$mas.blob"' not in text and '"$mas.ref"' not in text and '"$mas.derive"' not in text:
            return text
        return json.dumps(self._walk(json.loads(text)), default=str) + "\n"


class _Lines:
    """Resolved lines of a trace file: iterate, ``read()`` or use as a context manager."""

    def __init__(self, handle: TextIO) -> None:
        self._handle = handle
        self._resolver = BlobResolver()

    def __enter__(self) -> "_Lines":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __iter__(self) -> Iterator[str]:
        for raw in self._handle:
            if raw.strip():
                yield self._resolver.line(raw if raw.endswith("\n") else raw + "\n")

    def read(self) -> str:
        return "".join(self)

    def close(self) -> None:
        self._handle.close()


def is_zstd(path: str | Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == ZSTD_MAGIC
    except OSError:
        return False


def open_raw(path: str | Path) -> TextIO:
    """The file's text exactly as stored (packed), decompressed if it is zstd."""
    fh = open(path, "rb")
    if fh.read(4) != ZSTD_MAGIC:
        fh.seek(0)
        return io.TextIOWrapper(fh, encoding="utf-8", errors="replace")
    fh.seek(0)
    reader = zstandard.ZstdDecompressor().stream_reader(fh, read_across_frames=True)
    return io.TextIOWrapper(reader, encoding="utf-8", errors="replace")


def open_trace(path: str | Path) -> _Lines:
    return _Lines(open_raw(path))


def follow_trace(path: str | Path, *, poll: float = 0.2, from_start: bool = True) -> Iterator[str]:
    """Resolved lines of a file that is still being written; waits for more. Stops when the caller does.

    A zstd file is decoded as its frames arrive (the writer flushes one at least every half second), so a
    live run can be watched. ``from_start=False`` skips what is already there.
    """
    resolver = BlobResolver()
    decoder = None
    pending = b""
    seen_start = from_start
    with open(path, "rb") as fh:
        head = b""
        while len(head) < 4:
            head += fh.read(4 - len(head))
            if len(head) < 4:
                time.sleep(poll)
        fh.seek(0)
        if head == ZSTD_MAGIC:
            decoder = zstandard.ZstdDecompressor().decompressobj(read_across_frames=True)
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                seen_start = True
                time.sleep(poll)
                continue
            pending += decoder.decompress(chunk) if decoder else chunk
            *lines, pending = pending.split(b"\n")
            for raw in lines:
                text = raw.decode("utf-8", errors="replace")
                if text.strip():
                    resolved = resolver.line(text + "\n")
                    if seen_start:
                        yield resolved


def read_trace_text(path: str | Path) -> str:
    """The whole file as plain JSONL text, references resolved."""
    with open_trace(path) as lines:
        return lines.read()


def read_events(path: str | Path) -> Iterator[dict]:
    """Records of a trace file, one at a time. Lines that are not JSON objects are skipped."""
    with open_trace(path) as lines:
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def load_events(path: str | Path) -> list[dict]:
    return list(read_events(path))


class TraceWriter:
    """Append records to one trace file.

    ``compression`` is ``"zstd"`` or ``"none"``; ``"none"`` writes the old format (plain lines, no stored-once
    values). Zstd output is buffered and
    written as whole frames (256 KB or half a second, whichever is first, on the
    next record, and on ``flush`` / ``close``). The file is truncated when the
    writer is created.

    ``max_bytes`` caps the file on disk (compressed size for zstd); ``None``, the default, is no cap. A write that
    would take the file past the cap is not made: the writer appends one ``trace_truncated`` record
    (``reason: trace_max_bytes``, ``max_bytes``, ``bytes_written``, ``dropped``), drops every later record, and
    sets :attr:`truncated`. The file ends at most one marker (a few hundred bytes) over the cap. A zstd frame that
    would cross the cap is cut to the records that fit and written as a smaller last frame; only the rest is dropped.
    """

    TRUNCATED_KIND = "trace_truncated"
    TRUNCATED_REASON = "trace_max_bytes"

    def __init__(
        self,
        path: str | Path,
        *,
        compression: str = "zstd",
        level: int = DEFAULT_LEVEL,
        frame_bytes: int = _FLUSH_BYTES,
        max_bytes: int | None = None,
    ) -> None:
        if compression not in ("zstd", "none"):
            raise ValueError(f"traces.compression must be 'zstd' or 'none', not {compression!r}")
        if max_bytes is not None and (isinstance(max_bytes, bool) or int(max_bytes) < 1):
            raise ValueError(f"traces.max_bytes must be an integer >= 1 (or unset for no cap), not {max_bytes!r}")
        self.max_bytes = None if max_bytes is None else int(max_bytes)
        self.truncated: str | None = None  # the reason, once the cap stopped the file
        self._disk = 0
        self._dropped = 0
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._cctx = zstandard.ZstdCompressor(level=int(level)) if compression == "zstd" else None
        self._frame_bytes = frame_bytes
        self._packer = BlobPacker()
        self._lock = threading.Lock()
        self._buf: list[bytes] = []
        self._timer: threading.Thread | None = None
        self._size = 0
        self._last = time.monotonic()
        self._fd: int | None = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_TRUNC, 0o644)

    def write(self, record: dict, *, into: str | None = None) -> None:
        """Append one record; with ``into``, pack only that field (a stream frame's ``body``)."""
        with self._lock:
            if self._fd is None:
                raise RuntimeError("TraceWriter.write after close")
            if self.truncated:
                self._dropped += 1
                return
            if self._cctx is None:  # "none" is the old format: plain lines, every value in full
                packed = record
            else:
                packed = {**record, into: self._packer.pack(record[into])} if into else self._packer.pack(record)
            data = (json.dumps(packed, default=str) + "\n").encode("utf-8")
            if self._cctx is None:
                if self.max_bytes is not None and self._disk + len(data) > self.max_bytes:
                    self._truncate(1)
                    return
                self._write(data)
                return
            self._buf.append(data)
            self._size += len(data)
            if self._size >= self._frame_bytes or time.monotonic() - self._last >= _FLUSH_SECONDS:
                self._flush()
            elif self._timer is None:
                self._timer = new_thread(self._flush_later, daemon=True)
                self._timer.start()

    def _write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            written = os.write(self._fd, view)
            self._disk += written
            view = view[written:]

    def _truncate(self, dropped: int) -> None:
        """Stop the file at the cap: one marker record, then nothing more is written."""
        self.truncated = self.TRUNCATED_REASON
        self._dropped += dropped
        marker = {
            "kind": self.TRUNCATED_KIND,
            "reason": self.TRUNCATED_REASON,
            "max_bytes": self.max_bytes,
            "bytes_written": self._disk,
            "dropped": self._dropped,
            "ts": int(time.time() * 1000),
        }
        line = (json.dumps(marker) + "\n").encode("utf-8")
        self._write(self._cctx.compress(line) if self._cctx is not None else line)
        logger.warning(
            "trace %s reached traces.max_bytes=%s: later records are not written (%s bytes on disk)",
            self.path,
            self.max_bytes,
            self._disk,
        )

    def _flush(self) -> None:
        self._timer = None
        if self._buf and self._cctx is not None and not self.truncated:
            frame = self._cctx.compress(b"".join(self._buf))
            if self.max_bytes is not None and self._disk + len(frame) > self.max_bytes:
                kept = self._records_that_fit()
                if kept:
                    self._write(self._cctx.compress(b"".join(self._buf[:kept])))
                self._truncate(len(self._buf) - kept)
            else:
                self._write(frame)
        self._buf, self._size, self._last = [], 0, time.monotonic()

    def _records_that_fit(self) -> int:
        """How many of the buffered records, from the oldest, make a frame that stays within the cap."""
        low, high = 0, len(self._buf) - 1  # the whole buffer is known not to fit
        while low < high:
            mid = (low + high + 1) // 2
            if self._disk + len(self._cctx.compress(b"".join(self._buf[:mid]))) <= self.max_bytes:
                low = mid
            else:
                high = mid - 1
        return low

    def _flush_later(self) -> None:
        """Runs in a thread started by ``write``: what is still buffered after half a second goes to disk."""
        time.sleep(_FLUSH_SECONDS)
        self.flush()

    def flush(self) -> None:
        with self._lock:
            if self._fd is not None:
                self._flush()

    def close(self) -> None:
        with self._lock:
            if self._fd is not None:
                self._flush()
                os.close(self._fd)
                self._fd = None
