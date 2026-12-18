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
    NAME_OPTION = "filename"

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
    NAME_OPTION = "filename"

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
    return CodecSubject(lambda: cls(_store()), cls.__name__, _damage)


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(subject(cls), [inv_id])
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
    OVER_SERVER = True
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
    (SkipsBadRows, "CO-09"),
]


@pytest.mark.parametrize("inv_id", ["CO-09", "CO-13", "CO-14"])
def test_good_remote_is_correct(inv_id: str) -> None:
    (row,) = run_invariants(remote_subject(GoodRemote), [inv_id])
    assert row[2] == "ok", row[3]


@pytest.mark.parametrize(("cls", "inv_id"), REMOTE_MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in REMOTE_MUTANTS])
def test_remote_mutant_is_caught(cls: type, inv_id: str) -> None:
    (row,) = run_invariants(remote_subject(cls), [inv_id])
    assert row[2] in ("fail", "error"), row


def test_file_store_has_no_server_to_check() -> None:
    # not in its contract: no row at all, neither a pass nor a skip
    assert run_invariants(subject(Good), ["CO-13", "CO-14"]) == []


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
    damage = staticmethod(_damage)


# ---- the registered codecs -----------------------------------------------------------------------------------------


REGISTERED = ["events_filesystem", "kg_neo4j", "otel_traces_filesystem", "otel_traces_otlp", "otel_traces_clickhouse"]


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "codec")


def test_every_registered_codec_is_covered() -> None:
    assert _registered() == sorted(REGISTERED)


def test_a_codec_the_kit_cannot_build_a_store_for_fails() -> None:
    # kills: a codec the kit does not know being passed as not checked
    rows = {r[0]: r[2] for r in run_invariants(subject_for(Good, "unknown_store", {}))}
    assert set(rows.values()) <= {"error", "fail"}, rows


def test_a_codec_that_only_pushes_is_held_to_what_a_push_needs() -> None:
    # kills: a push-only codec being asked to read, a damaged store, or a name
    class PushOnly(GoodRemote):
        READS = False

        def decode(self, **opts):
            raise NotImplementedError

    rows = {r[0]: r[2] for r in run_invariants(remote_subject(PushOnly))}
    assert rows["CO-13"] == "ok"
    assert rows["CO-06"] in ("ok", "fail")  # it writes: a bad artifact is its to refuse
    for inv_id in ("CO-01", "CO-02", "CO-03", "CO-04", "CO-05", "CO-07", "CO-08", "CO-09", "CO-10", "CO-14"):
        assert inv_id not in rows, inv_id


def test_a_codec_that_declares_a_read_and_cannot_is_red() -> None:
    # kills: a declared READS that is not honoured being left out of the contract
    class SaysItReads(GoodRemote):
        def decode(self, **opts):
            raise NotImplementedError

    rows = {r[0]: r[2] for r in run_invariants(remote_subject(SaysItReads))}
    assert rows["CO-14"] in ("fail", "error")
    assert rows["CO-09"] in ("fail", "error")


def test_a_codec_that_only_queries_is_held_to_what_a_query_needs() -> None:
    # kills: a query-only codec being asked to push or to refuse an artifact
    class QueryOnly(GoodRemote):
        WRITES = False

        def encode(self, artifact, **opts):
            raise NotImplementedError

    rows = {r[0]: r[2] for r in run_invariants(remote_subject(QueryOnly))}
    assert {rows["CO-08"], rows["CO-09"], rows["CO-14"]} == {"ok"}, rows
    for inv_id in ("CO-01", "CO-03", "CO-05", "CO-06", "CO-07", "CO-13"):
        assert inv_id not in rows, inv_id


def test_a_codec_that_declares_a_push_and_cannot_is_red() -> None:
    # kills: a declared WRITES that is not honoured being left out of the contract
    class SaysItWrites(GoodRemote):
        def encode(self, artifact, **opts):
            raise NotImplementedError

    rows = {r[0]: r[2] for r in run_invariants(remote_subject(SaysItWrites))}
    assert rows["CO-13"] in ("fail", "error")
    assert rows["CO-06"] in ("fail", "error")


def test_a_codec_with_one_object_per_store_has_no_name_to_hold() -> None:
    # kills: the name invariants being run, or listed as skipped, on a codec that keeps one object per store
    class OneFile(Good):
        NAME_OPTION = None

        def encode(self, artifact, **opts):
            super().encode(artifact)

        def decode(self, **opts):
            return super().decode()

    assert run_invariants(subject(OneFile), ["CO-04", "CO-05"]) == []
    assert {r[2] for r in run_invariants(subject(OneFile))} == {"ok"}


def test_a_codec_that_declares_names_and_keeps_one_object_is_red() -> None:
    # kills: a declared NAME_OPTION that is not honoured being left out of the contract
    assert verdict(OneObject, "CO-04") in ("fail", "error")


# ---- a graph codec over the Neo4j that lives in the kit ------------------------------------------------------------


def _graph_codec():
    from mas.library.kg.codecs import Neo4jKGCodec

    return Neo4jKGCodec


def _graph_classes():
    base = _graph_codec()

    def unstorable(value) -> bool:
        if isinstance(value, dict):
            return any(unstorable(v) for v in value.values())
        if isinstance(value, list):
            return any(unstorable(v) for v in value)
        return not isinstance(value, (str, int, float, bool, type(None)))

    class GoodGraph(base):
        """The registered codec, refusing what it cannot store and reading a damaged graph as an error."""

        def encode(self, artifact, **opts):
            if isinstance(artifact, dict) and any(
                unstorable(item) for item in [*artifact.get("nodes", []), *artifact.get("edges", [])]
            ):
                raise TypeError("a value that is not JSON")
            super().encode(artifact, **opts)

        def decode(self, **opts):
            got = super().decode(**opts)
            for item in [*got["nodes"], *got["edges"]]:
                for key, value in item.items():
                    if isinstance(value, str) and value.startswith("__json__:"):
                        raise ValueError(f"{key} is not valid JSON in the store")
            return got

    class DropsAnEdge(GoodGraph):
        def encode(self, artifact, **opts):
            super().encode(
                {**artifact, "edges": artifact["edges"][:-1]} if isinstance(artifact, dict) else artifact, **opts
            )

    class MutatesArtifact(GoodGraph):
        def encode(self, artifact, **opts):
            super().encode(artifact, **opts)
            if isinstance(artifact, dict):
                artifact["nodes"].reverse()
                artifact["nodes"][0].pop("id", None)

    class Merges(GoodGraph):
        def encode(self, artifact, **opts):
            super().encode(artifact, **{k: v for k, v in opts.items() if k != "clear_run"})

    class KeepsTheOldOnAnEmptyGraph(GoodGraph):
        """Replaces on a graph with calls, and merges the one with a session alone: the empty half of CO-03."""

        def encode(self, artifact, **opts):
            if isinstance(artifact, dict) and len(artifact.get("nodes", [])) <= 1:
                opts = {k: v for k, v in opts.items() if k != "clear_run"}
            super().encode(artifact, **opts)

    class AcceptsAnything(GoodGraph):
        """Stores what it can of a document and drops, without a word, the node it cannot store."""

        def encode(self, artifact, **opts):
            if isinstance(artifact, dict):
                keep = [n for n in artifact.get("nodes", []) if not unstorable(n)]
                artifact = {**artifact, "nodes": keep}
            base.encode(self, artifact, **opts)

    class SwallowsDamage(GoodGraph):
        """Reads a graph whose stored value is damaged as an empty answer, not an error."""

        def decode(self, **opts):
            try:
                return super().decode(**opts)
            except Exception:  # noqa: BLE001
                return {"nodes": [], "edges": []}

    class EmptyWhenMissing(GoodGraph):
        def decode(self, **opts):
            if not opts:
                return {"nodes": [], "edges": []}
            return super().decode(**opts)

    class InMemory(GoodGraph):
        def encode(self, artifact, **opts):
            self.kept = artifact

        def decode(self, **opts):
            return self.kept

    class LeaksPassword(GoodGraph):
        def encode(self, artifact, **opts):
            raise RuntimeError(f"authentication failed for password {self.store.password}")

    class NoKind(GoodGraph):
        artifact_kind = ""

    return {
        c.__name__: c
        for c in (
            GoodGraph,
            DropsAnEdge,
            MutatesArtifact,
            Merges,
            KeepsTheOldOnAnEmptyGraph,
            AcceptsAnything,
            SwallowsDamage,
            EmptyWhenMissing,
            InMemory,
            LeaksPassword,
            NoKind,
        )
    }


GRAPH_MUTANTS = [
    ("DropsAnEdge", "CO-01"),
    ("MutatesArtifact", "CO-02"),
    ("Merges", "CO-03"),
    ("KeepsTheOldOnAnEmptyGraph", "CO-03"),
    ("AcceptsAnything", "CO-06"),
    ("AcceptsAnything", "CO-07"),
    ("EmptyWhenMissing", "CO-08"),
    ("SwallowsDamage", "CO-09"),
    ("InMemory", "CO-10"),
    ("NoKind", "CO-11"),
    ("LeaksPassword", "CO-12"),
]
GRAPH_NOT_APPLICABLE = {"CO-04", "CO-05", "CO-13", "CO-14"}  # one graph per store, no file name, no server of its own


def _graph_verdicts(name: str) -> dict[str, str]:
    cls = _graph_classes()[name]
    return {r[0]: r[2] for r in run_invariants(subject_for(cls, "kg_neo4j", {}))}


def test_a_good_graph_codec_holds_every_invariant_that_concerns_it() -> None:
    verdicts = _graph_verdicts("GoodGraph")
    assert set(verdicts) == set(INVARIANTS) - GRAPH_NOT_APPLICABLE
    assert set(verdicts.values()) == {"ok"}, verdicts


@pytest.mark.parametrize(("name", "inv_id"), GRAPH_MUTANTS, ids=[f"{n}-{i}" for n, i in GRAPH_MUTANTS])
def test_graph_mutant_is_caught(name: str, inv_id: str) -> None:
    assert _graph_verdicts(name)[inv_id] in ("fail", "error")


def test_a_shape_must_give_the_empty_artifact() -> None:
    # kills: a shape with no empty artifact being accepted and its CO-03 left half unchecked
    from mas.testkit.contracts.codec import Shape

    with pytest.raises(TypeError):
        Shape(
            samples=[],
            read=dict,
            differs=lambda a, b: None,
            tamper=lambda a: None,
            refused=[],
            failing=[],
            versions=(1, 2),
            kept=1,
        )


def test_every_invariant_of_a_graph_has_a_mutant() -> None:
    assert {i for _, i in GRAPH_MUTANTS} == set(INVARIANTS) - GRAPH_NOT_APPLICABLE


def test_the_fake_neo4j_refuses_a_statement_the_library_does_not_write() -> None:
    from mas.testkit.contracts.fake_neo4j import FakeNeo4j, UnsupportedStatement

    with FakeNeo4j().driver("bolt://x.invalid:7687", auth=("u", "p")).session(database="d") as session:
        with pytest.raises(UnsupportedStatement):
            session.run("MATCH (n) DETACH DELETE n")


def test_the_fake_neo4j_keeps_nothing_of_a_transaction_that_failed() -> None:
    from mas.testkit.contracts.fake_neo4j import FakeNeo4j

    server = FakeNeo4j()
    merge = "UNWIND $rows AS row\nMERGE (n:A {id: row.__id})\nSET n += row.__props"

    def write(tx):
        tx.run(merge, rows=[{"__id": "1", "__props": {"k": "v"}}])
        tx.run(merge, rows=[{"__id": "2", "__props": {"k": {"a": 1}}}])  # a map is not a property value

    with server.driver("bolt://x.invalid:7687").session(database="d") as session:
        with pytest.raises(TypeError):
            session.execute_write(write)
    assert not server.graphs.get(("x.invalid", "d")) or not server.graphs[("x.invalid", "d")].nodes


def test_the_fake_neo4j_that_is_down_raises_the_drivers_own_error() -> None:
    from mas.testkit.contracts.fake_neo4j import FakeNeo4j
    from neo4j.exceptions import ServiceUnavailable

    server = FakeNeo4j()
    server.down = True
    with server.driver("bolt://x.invalid:7687").session(database="d") as session:
        with pytest.raises(ServiceUnavailable):
            session.run("CREATE INDEX i IF NOT EXISTS FOR (n:A) ON (n.id)")


def test_the_real_driver_is_back_when_the_fake_is_done() -> None:
    from mas.testkit.contracts.fake_neo4j import FakeNeo4j, patched
    from neo4j import GraphDatabase

    before = GraphDatabase.__dict__["driver"]
    with patched(FakeNeo4j()):
        assert GraphDatabase.driver("bolt://x.invalid:7687").uri == "bolt://x.invalid:7687"
    assert GraphDatabase.__dict__["driver"] is before
