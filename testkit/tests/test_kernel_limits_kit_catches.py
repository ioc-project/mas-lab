#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kernel's own limits are mutation-tested: the kernel passes every invariant, and each mutant that removes or
bends an enforcement (tool timeouts, the trace cap, the end-of-run resource record) turns its invariant red."""

from __future__ import annotations

import json
import time
from collections.abc import Callable

import pytest
from mas.library.standard.lib.context.archive import persist, store
from mas.library.standard.lib.observability import trace_io
from mas.library.standard.lib.resources.probe import ProcessResourceProbe
from mas.runtime.driver.executors import tool
from mas.testkit.contracts.kernel_limits import INVARIANTS, KernelLimitsConformance, run_invariants


class TestKernelHoldsItsLimits(KernelLimitsConformance):
    pass


def _verdicts() -> dict[str, str]:
    return {r[0]: r[2] for r in run_invariants()}


def _real_tool_timeout() -> Callable:
    return tool._tool_timeout


def _no_timeout(*_a, **_k):
    return None


def _own_only(provider, tool, ctx, engine_s):
    lookup = getattr(provider, "tool_timeout_s", None)
    return lookup(tool, ctx=ctx) if callable(lookup) else None


def _largest(provider, tool, ctx, engine_s):
    lookup = getattr(provider, "tool_timeout_s", None)
    own = lookup(tool, ctx=ctx) if callable(lookup) else None
    bounds = [float(b) for b in (own, engine_s) if b is not None and b > 0]
    return max(bounds) if bounds else None


def _cuts_by_default(provider, tool, ctx, engine_s):
    real = _real_tool_timeout()
    return real(provider, tool, ctx, engine_s) or 0.05


def _truncate_without_marker(self, dropped):
    self.truncated = self.TRUNCATED_REASON
    self._dropped += dropped


def _cap_ignored(real_init):
    def init(self, *args, **kw):
        real_init(self, *args, **kw)
        self.max_bytes = None

    return init


def _default_cap(real_init):
    def init(self, path, **kw):
        real_init(self, path, **{**kw, "max_bytes": kw.get("max_bytes") or 1000})

    return init


def _keeps_writing(real_write):
    def write(self, record, *, into=None):
        was = self.truncated
        self.truncated = None
        try:
            real_write(self, record, into=into)
        finally:
            self.truncated = was or self.truncated

    return write


def _made_up_record(self, agent_id="mas"):
    return {"kind": "sys_stats", "agent_id": agent_id, "ts": int(time.time() * 1000), "stats": {}}


def _record_of_zeros(self, agent_id="mas"):
    """A record even where the operating system gave no numbers: zeros that read as a run that used nothing."""
    zeros = dict.fromkeys(("rss_peak_mb", "cpu_s", "children_rss_peak_mb", "children_cpu_s"), 0.0)
    return {"kind": "sys_stats", "agent_id": agent_id, "ts": 0, "stats": self.usage() or zeros}


def _ignores_cap_for_zstd(real_flush):
    def flush(self):
        cap, self.max_bytes = self.max_bytes, None if self._cctx is not None else self.max_bytes
        try:
            real_flush(self)
        finally:
            self.max_bytes = cap

    return flush


def _archive_cap_ignored(real):
    def persist_chunk(chunk, objects, keys, *, max_bytes=None, **kw):
        return real(chunk, objects, keys, max_bytes=None, **kw)

    return persist_chunk


def _archive_default_cap(real):
    def persist_chunk(chunk, objects, keys, *, max_bytes=None, **kw):
        return real(chunk, objects, keys, max_bytes=max_bytes or 1500, **kw)

    return persist_chunk


def _archive_drops_what_does_not_fit(real):
    """A chunk refused by the cap is dropped from memory as well: its text is lost."""

    def persist_chunk(chunk, objects, keys, *, max_bytes=None, **kw):
        ok = real(chunk, objects, keys, max_bytes=max_bytes, **kw)
        if not ok and getattr(chunk, "messages", None):
            chunk.messages = []
        return ok

    return persist_chunk


def _refuses_silently(self, chunk_id, bytes_on_disk, chunk_bytes):
    """A refused chunk leaves no event and never raises."""


def _refuses_and_never_raises(self, chunk_id, bytes_on_disk, chunk_bytes):
    """A refused chunk leaves its event, but on_overflow=error is not honoured."""
    if chunk_id not in self._refused:
        self._refused.add(chunk_id)
        self.limit_events.append(
            {
                "limit": "archive_max_bytes",
                "limit_value": self.max_bytes,
                "bytes_on_disk": bytes_on_disk,
                "chunk_bytes": chunk_bytes,
                "chunk_id": chunk_id,
                "action": "kept_in_memory",
            }
        )


def _patch_persist(m: pytest.MonkeyPatch, fn: Callable) -> None:
    m.setattr(persist, "persist_chunk", fn)
    m.setattr(store, "persist_chunk", fn)


MUTANTS: list[tuple[str, str, Callable[[pytest.MonkeyPatch], None]]] = [
    ("tool timeout removed", "KL-01", lambda m: m.setattr(tool, "_tool_timeout", _no_timeout)),
    ("engine.timeout ignored", "KL-02", lambda m: m.setattr(tool, "_tool_timeout", _own_only)),
    ("the larger bound applies", "KL-02", lambda m: m.setattr(tool, "_tool_timeout", _largest)),
    (
        "a default timeout cuts every call",
        "KL-03",
        lambda m: m.setattr(tool, "_tool_timeout", _cuts_by_default),
    ),
    (
        "trace cap ignored",
        "KL-04",
        lambda m: m.setattr(trace_io.TraceWriter, "__init__", _cap_ignored(trace_io.TraceWriter.__init__)),
    ),
    ("no marker at the cap", "KL-04", lambda m: m.setattr(trace_io.TraceWriter, "_truncate", _truncate_without_marker)),
    (
        "records written after the cap",
        "KL-04",
        lambda m: m.setattr(trace_io.TraceWriter, "write", _keeps_writing(trace_io.TraceWriter.write)),
    ),
    (
        "cap ignored for a compressed trace",
        "KL-04",
        lambda m: m.setattr(trace_io.TraceWriter, "_flush", _ignores_cap_for_zstd(trace_io.TraceWriter._flush)),
    ),
    (
        "a default cap when none is set",
        "KL-05",
        lambda m: m.setattr(trace_io.TraceWriter, "__init__", _default_cap(trace_io.TraceWriter.__init__)),
    ),
    (
        "archive cap ignored",
        "KL-07",
        lambda m: _patch_persist(m, _archive_cap_ignored(persist.persist_chunk)),
    ),
    (
        "a chunk past the archive cap is lost",
        "KL-07",
        lambda m: _patch_persist(m, _archive_drops_what_does_not_fit(persist.persist_chunk)),
    ),
    (
        "a default archive cap when none is set",
        "KL-08",
        lambda m: _patch_persist(m, _archive_default_cap(persist.persist_chunk)),
    ),
    (
        "a chunk refused by the archive cap leaves no event",
        "KL-07",
        lambda m: m.setattr(store.ConversationChunkStore, "_refuse", _refuses_silently),
    ),
    (
        "on_overflow=error does not raise",
        "KL-07",
        lambda m: m.setattr(store.ConversationChunkStore, "_refuse", _refuses_and_never_raises),
    ),
    ("an empty resource record", "KL-06", lambda m: m.setattr(ProcessResourceProbe, "sys_stats", _made_up_record)),
    (
        "a record of zeros where there are no numbers",
        "KL-06",
        lambda m: m.setattr(ProcessResourceProbe, "sys_stats", _record_of_zeros),
    ),
]


def test_the_kernel_holds_every_limit() -> None:
    assert _verdicts() == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("what", "inv_id", "mutate"), MUTANTS, ids=[m[0] for m in MUTANTS])
def test_mutant_is_caught(what: str, inv_id: str, mutate: Callable, monkeypatch: pytest.MonkeyPatch) -> None:
    mutate(monkeypatch)
    got = _verdicts()
    assert got[inv_id] in ("fail", "error"), f"{what}: {inv_id} is {got[inv_id]}"


def test_every_invariant_has_a_mutant() -> None:
    assert {m[1] for m in MUTANTS} == set(INVARIANTS)


def test_the_record_is_json() -> None:
    record = ProcessResourceProbe().sys_stats(agent_id="x")
    assert record is None or json.loads(json.dumps(record))["stats"]
