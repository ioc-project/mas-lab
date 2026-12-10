#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The codec kit is mutation-tested: each broken codec turns its named invariant red; registered ones pass."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest
from mas.lab.benchmark.codecs.base import Codec
from mas.lab.infra.datastore import DatastoreSpec
from mas.runtime.registry import get_registry
from mas.testkit.certify import known_findings
from mas.testkit.contracts.codec import INVARIANTS, CodecConformance, CodecSubject, run_invariants, subject_for


def _store() -> DatastoreSpec:
    return DatastoreSpec(type="filesystem", path=str(Path(tempfile.mkdtemp(prefix="mas-kit-codec-")) / "store"))


def _target(c, filename: str = "events.jsonl") -> Path:
    base = Path(c.store.path).resolve()
    out = (base / filename).resolve()
    if base not in out.parents:
        raise ValueError(f"{filename!r} is outside the store")
    return out


def _damage(c, opts: dict, filename: str = "events.jsonl") -> None:
    f = Path(c.store.path) / filename
    data = f.read_bytes()
    f.write_bytes(data[: len(data) // 2] if opts["mode"] == "cut" else b"\x00garbage{{{\n")


class Good(Codec):
    artifact_kind = "events"
    store_type = "filesystem"

    def encode(self, artifact, **opts):
        if not isinstance(artifact, list):
            raise TypeError("expected a list")
        text = "".join(json.dumps(item) + "\n" for item in artifact)  # all of it, or nothing is written
        out = _target(self, opts.get("filename", "events.jsonl"))
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out)

    def decode(self, **opts):
        out = _target(self, opts.get("filename", "events.jsonl"))
        if not out.exists():
            raise FileNotFoundError(out)
        return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]


class Lossy(Good):
    def encode(self, artifact, **opts):
        super().encode(
            [{k: v for k, v in e.items() if v is not None} if isinstance(e, dict) else e for e in artifact], **opts
        )


class Latin1(Good):
    def encode(self, artifact, **opts):
        out = _target(self, opts.get("filename", "events.jsonl"))
        out.parent.mkdir(parents=True, exist_ok=True)
        text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in artifact)
        out.write_text(text, encoding="latin-1", errors="replace")

    def decode(self, **opts):
        out = _target(self, opts.get("filename", "events.jsonl"))
        return [json.loads(line) for line in out.read_text(encoding="latin-1").splitlines() if line.strip()]


class MutatesArtifact(Good):
    def encode(self, artifact, **opts):
        super().encode(artifact, **opts)
        artifact.reverse()


class SharedResult(Good):
    cache: dict = {}

    def decode(self, **opts):
        out = _target(self, opts.get("filename", "events.jsonl"))
        key = (str(out), out.stat().st_mtime_ns, out.stat().st_size) if out.exists() else None
        if key is None or key not in self.cache:
            self.cache[key] = super().decode(**opts)
        return self.cache[key]


class Appends(Good):
    def encode(self, artifact, **opts):
        out = _target(self, opts.get("filename", "events.jsonl"))
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(item) + "\n" for item in artifact))


class OneObject(Good):
    def encode(self, artifact, **opts):
        super().encode(artifact)

    def decode(self, **opts):
        return super().decode()


class Escapes(Good):
    def encode(self, artifact, **opts):
        out = Path(self.store.path) / opts.get("filename", "events.jsonl")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps(i) + "\n" for i in artifact), encoding="utf-8")

    def decode(self, **opts):
        out = Path(self.store.path) / opts.get("filename", "events.jsonl")
        if not out.exists():
            raise FileNotFoundError(out)
        return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]


class AcceptsAnything(Good):
    def encode(self, artifact, **opts):
        super().encode(artifact if isinstance(artifact, list) else [{"value": str(artifact)}], **opts)


class Truncates(Good):
    def encode(self, artifact, **opts):
        out = _target(self, opts.get("filename", "events.jsonl"))
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            if not isinstance(artifact, list):
                raise TypeError("expected a list")
            for item in artifact:
                fh.write(json.dumps(item) + "\n")


class EmptyWhenMissing(Good):
    def decode(self, **opts):
        try:
            return super().decode(**opts)
        except FileNotFoundError:
            return []


class SkipsBadLines(Good):
    def decode(self, **opts):
        out = _target(self, opts.get("filename", "events.jsonl"))
        if not out.exists():
            raise FileNotFoundError(out)
        good = []
        for line in out.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                good.append(json.loads(line))
            except ValueError:
                continue
        return good


class ErrorShowsStore(Good):
    """Its error names the store it could not write to, password included."""

    def encode(self, artifact, **opts):
        if not isinstance(artifact, list):
            raise TypeError(f"cannot write {type(artifact).__name__} to {self.store}")
        super().encode(artifact, **opts)


class LogsStore(Good):
    """Logs the store it opens, the secret in it too."""

    def encode(self, artifact, **opts):
        import logging

        logging.getLogger("kit.codec").info("opening %s as %s", self.store.path, self.store.password)
        super().encode(artifact, **opts)


class InMemory(Codec):
    artifact_kind = "events"
    store_type = "filesystem"

    def __init__(self, store):
        super().__init__(store)
        self.kept: dict = {}

    def encode(self, artifact, **opts):
        if not isinstance(artifact, list):
            raise TypeError("expected a list")
        json.dumps(artifact)
        self.kept[opts.get("filename", "events.jsonl")] = json.loads(json.dumps(artifact))

    def decode(self, **opts):
        name = opts.get("filename", "events.jsonl")
        if name not in self.kept:
            raise FileNotFoundError(name)
        return json.loads(json.dumps(self.kept[name]))


class NoKind(Good):
    store_type = "File System"


def subject(cls: type) -> CodecSubject:
    return CodecSubject(lambda: cls(_store()), cls.__name__, "filename", _damage)


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(subject(cls), [inv_id])
    return row[2]


def verdict_one_object(inv_id: str) -> str:
    (row,) = run_invariants(CodecSubject(lambda: OneObject(_store()), "OneObject", None, _damage), [inv_id])
    return row[2]


MUTANTS = [
    (Lossy, "CO-01"),
    (Latin1, "CO-01"),
    (MutatesArtifact, "CO-02"),
    (SharedResult, "CO-02"),
    (Appends, "CO-03"),
    (OneObject, "CO-04"),
    (Escapes, "CO-05"),
    (AcceptsAnything, "CO-06"),
    (Truncates, "CO-07"),
    (EmptyWhenMissing, "CO-08"),
    (SkipsBadLines, "CO-09"),
    (InMemory, "CO-10"),
    (NoKind, "CO-11"),
    (ErrorShowsStore, "CO-12"),
    (LogsStore, "CO-12"),
]


# ---- the codecs that talk to a server --------------------------------------------------------------------------------


class GoodRemote(Codec):
    """Pushes spans to a collector and reads them back from a database, both over HTTP."""

    artifact_kind = "events"
    store_type = "remote"
    batch = 200

    def _post(self, spans: list[dict]) -> None:
        import urllib.request

        body = json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}).encode()
        req = urllib.request.Request(self.store.uri + "/v1/traces", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310  (loopback fake)
            if resp.status not in (200, 204):
                raise RuntimeError(f"collector answered {resp.status}")

    def encode(self, artifact, **opts):
        step = opts.get("batch_size", self.batch)
        spans = [
            {
                "traceId": a["context"]["trace_id"][2:],
                "spanId": a["context"]["span_id"][2:],
                "parentSpanId": (a["parent_id"] or "")[2:],
                "name": a["name"],
            }
            for a in artifact
        ]
        for i in range(0, len(spans), step):
            self._post(spans[i : i + step])

    def _rows(self, session_id: str) -> str:
        import urllib.parse
        import urllib.request

        sql = "SELECT * FROM t WHERE SpanAttributes['session.id'] = " + self._quote(session_id)
        url = self.store.uri + "/?" + urllib.parse.urlencode({"query": sql})
        with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310
            return resp.read().decode()

    @staticmethod
    def _quote(text: str) -> str:
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

    def decode(self, **opts):
        out = []
        for line in self._rows(opts["session_id"]).splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or "SpanId" not in row:
                raise ValueError(f"not a span row: {line[:80]}")
            out.append(
                {
                    "name": row["SpanName"],
                    "context": {"trace_id": "0x" + row["TraceId"], "span_id": "0x" + row["SpanId"]},
                    "parent_id": ("0x" + row["ParentSpanId"]) if row["ParentSpanId"] else None,
                    "attributes": row["SpanAttributes"],
                }
            )
        return out


class DropsLastBatch(GoodRemote):
    def encode(self, artifact, **opts):
        step = opts.get("batch_size", self.batch)
        super().encode(artifact[: len(artifact) - len(artifact) % step or None], **opts)


class SwallowsRefusal(GoodRemote):
    def _post(self, spans):
        try:
            super()._post(spans)
        except Exception:  # noqa: BLE001
            return


class IgnoresStatus(GoodRemote):
    """Reads the status of a refusal as a success: HTTP errors are never raised."""

    def _post(self, spans):
        import urllib.error

        try:
            super()._post(spans)
        except urllib.error.HTTPError:
            return


class EmptyOnError(GoodRemote):
    def _rows(self, session_id):
        try:
            return super()._rows(session_id)
        except Exception:  # noqa: BLE001
            return ""


class SkipsBadRows(GoodRemote):
    def decode(self, **opts):
        out = []
        for line in self._rows(opts["session_id"]).splitlines():
            try:
                row = json.loads(line)
                out.append(
                    {
                        "name": row["SpanName"],
                        "context": {"trace_id": "0x" + row["TraceId"], "span_id": "0x" + row["SpanId"]},
                        "parent_id": ("0x" + row["ParentSpanId"]) if row["ParentSpanId"] else None,
                        "attributes": row["SpanAttributes"],
                    }
                )
            except (ValueError, KeyError, TypeError):
                continue
        return out


class SessionInSql(GoodRemote):
    @staticmethod
    def _quote(text):
        return "'" + text + "'"


class OutOfOrder(GoodRemote):
    def decode(self, **opts):
        return sorted(super().decode(**opts), key=lambda s: s["name"], reverse=True)


def remote_subject(cls: type) -> CodecSubject:
    return CodecSubject(
        lambda: cls(DatastoreSpec(type="remote", uri="http://127.0.0.1:9")),
        cls.__name__,
        remote=lambda url: cls(DatastoreSpec(type="remote", uri=url)),
        query_opts={"session_id": "kit-session"},
    )


REMOTE_MUTANTS = [
    (DropsLastBatch, "CO-13"),
    (SwallowsRefusal, "CO-13"),
    (IgnoresStatus, "CO-13"),
    (EmptyOnError, "CO-14"),
    (SkipsBadRows, "CO-14"),
    (SessionInSql, "CO-14"),
    (OutOfOrder, "CO-14"),
]


@pytest.mark.parametrize("inv_id", ["CO-13", "CO-14"])
def test_good_remote_is_correct(inv_id: str) -> None:
    (row,) = run_invariants(remote_subject(GoodRemote), [inv_id])
    assert row[2] == "ok", row[3]


@pytest.mark.parametrize(("cls", "inv_id"), REMOTE_MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in REMOTE_MUTANTS])
def test_remote_mutant_is_caught(cls: type, inv_id: str) -> None:
    (row,) = run_invariants(remote_subject(cls), [inv_id])
    assert row[2] in ("fail", "error"), row


def test_file_store_has_no_server_to_check() -> None:
    assert verdict(Good, "CO-13") == "skip"
    assert verdict(Good, "CO-14") == "skip"


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS if i not in ("CO-13", "CO-14")} == dict.fromkeys(
        [i for i in INVARIANTS if i not in ("CO-13", "CO-14")], "ok"
    )


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS + REMOTE_MUTANTS} == set(INVARIANTS)


class TestGoodConformance(CodecConformance):
    make = staticmethod(lambda: Good(_store()))
    name_opt = "filename"
    damage = staticmethod(_damage)


# ---- the registered codecs -----------------------------------------------------------------------------------------


def _subject(name: str) -> CodecSubject:
    cls = get_registry().resolve(f"mas.codec.{name}").load_class()
    return subject_for(cls, name, {})


REGISTERED = ["events_filesystem", "kg_neo4j", "otel_traces_filesystem", "otel_traces_otlp", "otel_traces_clickhouse"]

# What a registered codec does that breaks an invariant: reported, not hidden.
FINDINGS: dict[str, dict[str, str]] = {}
for (_kind, _plugin, _inv), _why in known_findings().items():
    if _kind == "codec":
        FINDINGS.setdefault(_plugin.replace("-", "_"), {})[_inv] = _why


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "codec")


def test_every_registered_codec_is_covered() -> None:
    assert _registered() == sorted(REGISTERED)


@pytest.mark.parametrize("name", sorted(REGISTERED))
def test_registered_codec_holds(name: str) -> None:
    known = FINDINGS.get(name, {})
    rows = run_invariants(_subject(name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip") and i not in known] == []


@pytest.mark.parametrize(
    ("name", "inv_id"),
    [
        pytest.param(n, i, marks=pytest.mark.xfail(strict=True, reason=f"FINDING: {why}"))
        for n, found in FINDINGS.items()
        for i, why in found.items()
    ],
)
def test_registered_codec_finding(name: str, inv_id: str) -> None:
    (row,) = run_invariants(_subject(name), [inv_id])
    assert row[2] == "ok", row[3]


def test_a_codec_with_no_store_to_run_on_is_checked_only_where_it_applies() -> None:
    # kills: invariants that need a store being run on a codec the kit cannot give one, or skipped ones missing
    subject = CodecSubject(lambda: Good(_store()), "Good", "filename", _damage, applies=frozenset({"CO-11"}))
    rows = {row[0]: row[2] for row in run_invariants(subject)}
    assert list(rows) == list(INVARIANTS)
    assert rows["CO-11"] == "ok"
    assert {v for i, v in rows.items() if i != "CO-11"} == {"skip"}
    assert [r[0] for r in run_invariants(subject, ["CO-11", "CO-01"])] == ["CO-01", "CO-11"]
