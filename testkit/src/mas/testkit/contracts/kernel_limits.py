#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kernel's own limits: what it enforces for every plugin, whichever plugins are installed.

Some production levers are not plugins. A tool call that takes longer than its ``timeout_seconds`` (or than the
deployment's ``engine.timeout``) is cancelled and answered with an error; a trace file stops at ``traces.max_bytes``
with one marker record; a run's end records its peak memory and CPU time. There is nothing to register and nothing to
certify, so this kit has no subject: it runs against the kernel in the process, and a test replaces the enforcement with
a version that does not enforce (a mutant) to see the invariant turn red.

Run it in pytest::

    from mas.testkit.contracts.kernel_limits import KernelLimitsConformance

    class TestKernel(KernelLimitsConformance):
        pass

The permissive default is checked as much as the limit: with no limit set, nothing is cut.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.lib.observability import trace_io
from mas.runtime.driver.executors.tool import _acall_provider
from mas.runtime.reliability.classes import ClassifiedFailure
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()


class _Tools:
    """A provider with one tool that waits ``delay`` seconds, then answers ``done``; ``own`` is the limit its manifest
    declares (``timeout_seconds``)."""

    def __init__(self, delay: float, own: float | None = None) -> None:
        self.delay, self.own, self.finished = delay, own, False

    def tool_timeout_s(self, tool: str, *, ctx: Any = None) -> float | None:  # noqa: ARG002
        return self.own

    async def acall_tool(self, name: str, arguments: dict[str, Any], **_kw: Any) -> str:  # noqa: ARG002
        await asyncio.sleep(self.delay)
        self.finished = True
        return "done"


def _call(tools: _Tools, engine_s: float | None = None) -> str:
    return asyncio.run(
        _acall_provider(
            tools, "slow", {}, ctx=None, user="", caller_call_id="kit", timeout_s=engine_s, honour_tool_timeouts=True
        )  # type: ignore[arg-type]
    )


def _outcome(tools: _Tools, engine_s: float | None = None) -> str:
    """``done``, or the code of the failure that ended the call."""
    try:
        return _call(tools, engine_s)
    except ClassifiedFailure as exc:
        return exc.code or "failed"


_OVER = 1.0  # a tool that would run this long, when it is meant to be cut
_QUICK = 0.01


@invariant(
    "KL-01",
    "A tool whose manifest declares timeout_seconds is cancelled when a call takes longer: the call ends in about that "
    "time with the code TOOL_TIMEOUT, the tool is not waited for, and a quicker call still returns its result.",
)
def _own_timeout(_s: object) -> None:
    import time

    tools = _Tools(_OVER, own=0.05)
    started = time.monotonic()
    got = _outcome(tools)
    assert got == "TOOL_TIMEOUT", f"a tool over its timeout_seconds ended with {got!r}"
    assert time.monotonic() - started < _OVER / 2, "the call waited for the tool instead of cancelling it"
    assert not tools.finished, "the cancelled tool ran to the end"
    assert _outcome(_Tools(_QUICK, own=2.0)) == "done", "a tool within its timeout_seconds did not return"


@invariant(
    "KL-02",
    "The deployment's engine.timeout bounds a tool that sets none, and where both are set the smaller applies.",
)
def _engine_timeout(_s: object) -> None:
    assert _outcome(_Tools(_OVER), engine_s=0.05) == "TOOL_TIMEOUT", "engine.timeout did not bound a tool with no limit"
    assert _outcome(_Tools(_OVER, own=3600), engine_s=0.05) == "TOOL_TIMEOUT", "a larger own limit beat engine.timeout"
    assert _outcome(_Tools(_OVER, own=0.05), engine_s=3600) == "TOOL_TIMEOUT", (
        "a larger engine.timeout beat the own limit"
    )
    assert _outcome(_Tools(_QUICK, own=0.5), engine_s=3600) == "done", "a call within both limits did not return"


@invariant("KL-03", "With no limit set, a call is never cut: the default stays permissive.")
def _no_limit_no_cut(_s: object) -> None:
    tools = _Tools(0.3)  # longer than every limit the other checks use
    assert _outcome(tools) == "done" and tools.finished, "a tool with no limit was cut"
    for off in (0, 0.0, None):
        assert _outcome(_Tools(0.1), engine_s=off) == "done", f"an engine timeout of {off!r} cut a call"


def _write_all(path: Path, n: int, *, compression: str, max_bytes: int | None) -> trace_io.TraceWriter:
    writer = trace_io.TraceWriter(path, compression=compression, max_bytes=max_bytes, frame_bytes=1)
    for i in range(n):
        writer.write({"kind": "event", "i": i, "pad": "x" * 100})
    writer.close()
    return writer


@invariant(
    "KL-04",
    "A trace file stops at traces.max_bytes, plain or compressed: it holds the records written before the cap in "
    "order, one trace_truncated record with the reason trace_max_bytes and a count of what was dropped, and no "
    "record after it; it ends within a marker of the cap; and the run is never stopped (no write raises).",
)
def _trace_cap(_s: object) -> None:
    cap, n = 2000, 200
    for compression in ("none", "zstd"):
        with tempfile.TemporaryDirectory(prefix="mas-kit-trace-") as tmp:
            path = Path(tmp) / "events.jsonl"
            writer = _write_all(path, n, compression=compression, max_bytes=cap)
            size = path.stat().st_size
            assert size <= cap + 600, f"{compression}: the file is {size} bytes under a cap of {cap}"
            events = trace_io.load_events(path)
            kinds = [e.get("kind") for e in events]
            assert kinds.count("trace_truncated") == 1 and kinds[-1] == "trace_truncated", (
                f"{compression}: the file does not end with exactly one trace_truncated record: {kinds[-3:]}"
            )
            marker = events[-1]
            assert marker.get("reason") == "trace_max_bytes" and marker.get("max_bytes") == cap, marker
            kept = [e["i"] for e in events if e.get("kind") == "event"]
            assert kept == list(range(len(kept))), f"{compression}: the records kept are not the first ones, in order"
            assert len(kept) < n and writer.truncated, f"{compression}: nothing was cut at the cap"
            assert marker.get("dropped", 0) >= 1, f"{compression}: the marker counts no dropped record"


@invariant(
    "KL-05",
    "With no cap, a trace keeps every record, plain or compressed; a cap that is not a whole number of bytes is "
    "refused when the writer is made.",
)
def _trace_no_cap(_s: object) -> None:
    n = 200
    for compression in ("none", "zstd"):
        with tempfile.TemporaryDirectory(prefix="mas-kit-trace-") as tmp:
            path = Path(tmp) / "events.jsonl"
            writer = _write_all(path, n, compression=compression, max_bytes=None)
            events = trace_io.load_events(path)
            assert [e["i"] for e in events] == list(range(n)) and not writer.truncated, (
                f"{compression}: a trace with no cap lost records ({len(events)} of {n})"
            )
            for bad in (0, -5, True):
                with pytest.raises(ValueError):
                    trace_io.TraceWriter(Path(tmp) / "bad.jsonl", compression=compression, max_bytes=bad)


@invariant(
    "KL-06",
    "The record of a run's end (sys_stats) holds the peak memory and CPU time of the process and of its ended "
    "children as non-negative numbers, is JSON, and is absent, not wrong, when the numbers cannot be read.",
)
def _sys_stats(_s: object) -> None:
    from mas.runtime.contracts.observability import ObservabilityPlugin
    from mas.runtime.contracts.resource_probe import USAGE_KEYS, new_resource_probe
    from mas.runtime.driver.obs_sinks import ObsPluginSet

    class Collect(ObservabilityPlugin):
        plugin_id = "kit-collect"

        def __init__(self) -> None:
            self.records: list[dict] = []

        def write_record(self, record: dict) -> None:
            self.records.append(record)

    def closed_run() -> list[dict]:
        plugin = Collect()
        ObsPluginSet(plugins=[plugin], sys_stats=True).close()
        return plugin.records

    probe_cls = type(new_resource_probe())
    assert new_resource_probe().usage(), (
        "the installed resource probe gives no peak memory or CPU time (the standard one reads them from the POSIX "
        "resource module)"
    )
    (record,) = closed_run()
    assert record["kind"] == "sys_stats" and record["agent_id"], record
    stats = json.loads(json.dumps(record["stats"]))
    for key in USAGE_KEYS:
        assert isinstance(stats.get(key), (int, float)) and stats[key] >= 0, f"{key} is {stats.get(key)!r}"
    assert stats["rss_peak_mb"] > 0 and stats["cpu_s"] > 0, "a running process reports no memory or CPU time"
    real = probe_cls.usage
    probe_cls.usage = lambda self: {}  # type: ignore[method-assign]  (an operating system with no numbers)
    try:
        assert closed_run() == [], "a record is made up where there are no numbers"
    finally:
        probe_cls.usage = real  # type: ignore[method-assign]


def _store(directory: Path, max_bytes: int | None, *, on_overflow: str | None = None) -> Any:
    from mas.library.standard.lib.context.archive.store import ConversationChunkStore
    from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore

    store = ConversationChunkStore()
    store.configure(
        persist_dir=str(directory),
        object_store=FilesystemObjectStore(directory),
        max_bytes=max_bytes,
        on_overflow=on_overflow,
    )
    return store


def _turns(store: Any, n: int) -> list[str]:
    return [store.append_turn([{"role": "user", "content": f"turn {i} " + "x" * 200}]) for i in range(n)]


def _disk(directory: Path) -> int:
    return sum(p.stat().st_size for p in directory.glob("*.blob"))


@invariant(
    "KL-07",
    "The on-disk conversation archive stops at mas_ctl.archive.max_bytes: the folder never holds more than the cap, "
    "the chunks written before it stay, a chunk that does not fit is kept in memory and still readable, each one "
    "refused leaves one event (limit, cap, sizes), and the run goes on; with on_overflow=error it raises instead.",
)
def _archive_cap(_s: object) -> None:
    cap, n = 3000, 40
    with tempfile.TemporaryDirectory(prefix="mas-kit-archive-") as tmp:
        directory = Path(tmp) / "archive"
        store = _store(directory, cap)
        ids = _turns(store, n)
        assert _disk(directory) <= cap, f"the archive holds {_disk(directory)} bytes under a cap of {cap}"
        written = set(store.payload_keys)
        assert 0 < len(written) < n, f"{len(written)} of {n} chunks were written under the cap"
        assert written == set(ids[: len(written)]), "the chunks kept on disk are not the first ones"
        for cid in ids:
            assert store._messages_of(store.chunks[cid]), "a chunk past the cap was lost instead of kept in memory"
        assert not any(store.chunks[cid].spilled for cid in ids if cid not in written), (
            "a chunk that is not on disk was dropped from memory"
        )
        refused = [cid for cid in ids if cid not in written]
        events = store.pop_limit_events()
        assert {e.get("chunk_id") for e in events} == set(refused), (
            f"{len(refused)} chunks were refused by the cap and {len(events)} events say so"
        )
        for event in events:
            assert event.get("limit") == "archive_max_bytes" and event.get("limit_value") == cap, event
            assert event.get("action") == "kept_in_memory", event
        assert not store.pop_limit_events(), "an archive limit event was reported twice"
        strict = _store(Path(tmp) / "strict", cap, on_overflow="error")
        try:
            _turns(strict, n)
        except Exception as exc:
            assert str(cap) in str(exc), f"the archive error does not name the cap: {exc}"
        else:
            raise AssertionError("on_overflow=error kept a refused chunk in memory instead of raising")


@invariant(
    "KL-08",
    "With no archive cap, every chunk is written; a cap that is not a whole number of bytes of at least 1, or an "
    "on_overflow that is neither trim nor error, is refused.",
)
def _archive_no_cap(_s: object) -> None:
    with tempfile.TemporaryDirectory(prefix="mas-kit-archive-") as tmp:
        directory = Path(tmp) / "archive"
        store = _store(directory, None)
        ids = _turns(store, 40)
        assert set(store.payload_keys) == set(ids), "an archive with no cap lost chunks"
        for bad in (0, -1, True):
            with pytest.raises(ValueError):
                _store(Path(tmp) / "bad", bad)
        with pytest.raises(ValueError):
            _store(Path(tmp) / "bad-mode", 1000, on_overflow="ignore")


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class KernelLimitsConformance(Conformance):
    """Pytest mixin: subclass it and every invariant runs as a test against the kernel in this process."""

    kit = KIT

    def _subject(self) -> None:
        return None
