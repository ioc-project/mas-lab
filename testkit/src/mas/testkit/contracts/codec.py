#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The codec conformance kit.

A codec is an encoder and decoder pair for one kind of artifact (events, traces) and one kind of store:
``encode(artifact, **opts)`` writes it and ``decode(**opts)`` reads it back.
Pipelines move the results of a lab experiment through
codecs, so what goes in must come out, a later write must replace an earlier one, what an experiment does not name
must not be touched, and a bad artifact or a damaged store must be an error, not a quietly shorter result. The options
of a pipeline step come from its YAML, so a file name in them is untrusted: it must not reach outside the store.

A codec may do one direction only (a push to a collector, a query of a database): it declares so (``WRITES`` and
``READS``), the invariants that need both are not in its contract, and the one direction is checked against a fake
server of its own (``remote``: a server on a loopback port, an OTLP collector and a ClickHouse in one). What a codec
declares is read from its class: ``WRITES``, ``READS``, ``NAME_OPTION`` (it keeps several named objects in a store) and
``OVER_SERVER`` (its store is a server).

The kit gives the codec a store of its own: ``make()`` returns a codec over an empty store,
and for a filesystem store ``codec.store.path`` is the directory.

Run it from the command line, ``mas-ctl verify --plugin codec events_filesystem``, or in pytest::

    class TestMyCodec(CodecConformance):
        make = staticmethod(make_my_codec)
"""

from __future__ import annotations

import atexit
import copy
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class Shape:
    """What a codec stores when it is not a list of events: the artifacts to store, how to ask for one back, what
    makes two of them the same, and the broken ones to refuse. Every invariant runs on it as it runs on a list."""

    samples: list[tuple[str, Any]]
    """Artifacts of every difficulty the store must keep: ``(label, artifact)``."""
    read: Callable[[Any], dict]
    """The options ``decode`` needs to find this artifact (the session it was stored under)."""
    differs: Callable[[Any, Any], str | None]
    """Why what came back is not what was stored (``None``: it is the same; what a store adds on its own is allowed)."""
    tamper: Callable[[Any], None]
    """Changes a decoded artifact in place, every way a caller might."""
    refused: list[tuple[str, Any]]
    """Artifacts the codec cannot store and must refuse with a TypeError or ValueError."""
    failing: list[tuple[str, Any]]
    """Artifacts whose encode fails or is refused after the store holds ``kept``, and must leave it as it was."""
    versions: tuple[Any, Any]
    """An artifact and a smaller one under the same address: the second encode must replace the first."""
    kept: Any
    """An artifact that is stored first and must survive a failed encode."""
    empty: Any
    """The smallest artifact at that address (a graph: the session with no call), written over ``versions`` and read
    back as nothing more."""
    write: dict[str, Any] = field(default_factory=dict)
    """Options a caller gives to make an encode replace what is at the address (``clear_run`` for a graph, whose plain
    push is an upsert that merges: that is the documented behaviour, the guarantee is about the encode that asks)."""
    missing: dict[str, Any] = field(default_factory=dict)
    """Options of a decode of what was never stored."""


@dataclass
class CodecSubject:
    make: Callable[[], Any]
    name: str
    damage: Callable[[Any, dict], None] | None = None
    """Corrupts what ``encode(..., **opts)`` stored (a truncated file); ``None`` when the store cannot be damaged by the kit."""  # noqa: E501
    remote: Callable[[str], Any] | None = None
    """A codec of the same kind over the server at a base url (``http://127.0.0.1:port``); ``None`` for a file store."""
    query_opts: dict[str, Any] | None = None
    """The options ``decode`` needs to ask a server for the spans of one session (``session_id``)."""
    shape: Shape | None = None
    """What it stores when that is not a list of events (a graph); ``None`` for a list."""
    plugin: type | None = None
    """The codec class, when ``make`` cannot be called to find it."""

    def codec(self) -> Any:
        return self.make()

    def plugin_class(self) -> type:
        return self.plugin or type(self.make())

    @property
    def name_opt(self) -> str | None:
        """The option that names the stored object, as the codec class declares it (``NAME_OPTION``)."""
        return getattr(self.plugin_class(), "NAME_OPTION", None)

    def opts(self, name: str | None = None) -> dict:
        return {self.name_opt: name} if self.name_opt and name else {}


def declared(subject: CodecSubject) -> set[str]:
    """The optional features the codec class declares (``WRITES``, ``READS``, ``NAME_OPTION``, ``OVER_SERVER``)."""
    cls = subject.plugin_class()
    writes, reads = bool(getattr(cls, "WRITES", True)), bool(getattr(cls, "READS", True))
    named = bool(getattr(cls, "NAME_OPTION", None))
    server = bool(getattr(cls, "OVER_SERVER", False))
    features = set()
    if writes:
        features.add("writes")
    if reads:
        features.add("reads")
    if writes and reads:
        features.add("round_trip")
    if named and writes:
        features.add("names")
    if named and writes and reads:
        features.add("named_round_trip")
    if server and writes:
        features.add("pushes")
    if server and reads:
        features.add("queries")
    return features


def _artifacts() -> list[tuple[str, list]]:
    big = [{"i": i, "name": f"span-{i}", "attrs": {"k": [i, None, {"x": i / 3}]}} for i in range(500)]
    return [
        ("empty", []),
        ("one empty event", [{}]),
        ("one event", [{"a": 1}]),
        ("null values", [{"a": None, "b": 1}, {"a": None}]),
        ("nested values", [{"a": {"b": [1, 2.5, None, True, False, "s", {"c": []}]}}]),
        ("unicode and escapes", [{"t": 'é日本\n\t"quote" \\   \x00 😀', "é": 1}]),
        (
            "big and small numbers",
            [{"big": 10**30, "neg": -(10**30), "f": 1e308, "tiny": 5e-324, "zero": 0, "nz": -0.0}],
        ),
        ("empty containers", [{"l": [], "d": {}, "s": ""}]),
        ("a long text", [{"t": "x" * 200_000}]),
        ("many events", big),
        ("events that look alike", [{"a": 1}, {"a": 1}, {"a": 1}]),
    ]


def _writes(c: Any, artifact: Any, **opts: Any) -> None:
    c.encode(copy.deepcopy(artifact), **opts)


def _samples(s: CodecSubject) -> list[tuple[str, Any]]:
    return s.shape.samples if s.shape else _artifacts()


def _read(s: CodecSubject, artifact: Any) -> dict:
    return s.shape.read(artifact) if s.shape else {}


def _write(s: CodecSubject) -> dict:
    return s.shape.write if s.shape else {}


def _differs(s: CodecSubject, got: Any, want: Any) -> str | None:
    """Why ``got`` is not ``want``, or ``None`` when it is."""
    if s.shape:
        return s.shape.differs(got, want)
    return None if got == want else _why(got, want)


@invariant(
    "CO-01", "What is encoded is decoded as it was: events with nested, unicode, huge and empty values come back equal."
)
def _roundtrip(s: CodecSubject) -> None:
    for label, artifact in _samples(s):
        c = s.codec()
        _writes(c, artifact, **_write(s))
        got = c.decode(**_read(s, artifact))
        why = _differs(s, got, artifact)
        assert why is None, f"{label}: what came back is not what was stored ({why})"


def _why(got: Any, want: Any) -> str:
    if not isinstance(got, list):
        return f"a {type(got).__name__}, not a list"
    if len(got) != len(want):
        return f"{len(got)} item(s), not {len(want)}"
    first = next(i for i, (a, b) in enumerate(zip(got, want, strict=True)) if a != b)
    return f"item {first} differs"


@invariant(
    "CO-02",
    "Encoding does not change the artifact, and a decoded artifact is the caller's own: changing it changes nothing stored.",  # noqa: E501
)
def _isolated(s: CodecSubject) -> None:
    c = s.codec()
    art = s.shape.kept if s.shape else [{"a": [1, {"b": 2}], "c": "x"}, {"d": None}]
    before = copy.deepcopy(art)
    c.encode(art, **_write(s))
    assert art == before, "encode changed the artifact it was given"
    read = _read(s, art)
    got = c.decode(**read)
    if s.shape:
        s.shape.tamper(got)
    else:
        got[0]["a"].append("late")
        got.append({"extra": 1})
        got[1].clear()
    why = _differs(s, c.decode(**read), before)
    assert why is None, f"a change to a decoded artifact reached what is stored ({why})"


@invariant(
    "CO-03",
    "A later encode replaces the earlier one: nothing of the first is left, even when the second is shorter or empty "
    "(with the options that ask for a replacement where the store's plain write merges: a graph's clear_run).",
)
def _replaces(s: CodecSubject) -> None:
    c = s.codec()
    first, second = s.shape.versions if s.shape else ([{"n": i, "pad": "p" * 50} for i in range(20)], [{"n": "only"}])
    read, write = _read(s, second), _write(s)
    _writes(c, first, **write)
    _writes(c, second, **write)
    why = _differs(s, c.decode(**read), second)
    assert why is None, f"the second encode did not replace the first ({why})"
    _writes(c, second, **write)
    why = _differs(s, c.decode(**read), second)
    assert why is None, f"encoding the same artifact twice changed it ({why})"
    empty = s.shape.empty if s.shape else []
    _writes(c, empty, **write)
    why = _differs(s, c.decode(**read), empty)
    assert why is None, f"encoding an empty artifact left the earlier one ({why})"


@invariant("CO-04", "Two names are two objects: what is stored under one name is not touched by another.")
def _names(s: CodecSubject) -> None:
    c = s.codec()
    a, b = [{"v": "a"}], [{"v": "b"}, {"v": "b2"}]
    _writes(c, a, **s.opts("one.jsonl"))
    _writes(c, b, **s.opts("two.jsonl"))
    assert c.decode(**s.opts("one.jsonl")) == a, "the second name overwrote the first"
    assert c.decode(**s.opts("two.jsonl")) == b, "the second name did not keep its own artifact"
    _writes(c, [{"v": "a2"}], **s.opts("one.jsonl"))
    assert c.decode(**s.opts("two.jsonl")) == b, "writing one name changed another"


def _outside(c: Any) -> dict[str, bytes]:
    store = Path(c.store.path).resolve()
    parent = store.parent
    return {
        str(f.relative_to(parent)): f.read_bytes()
        for f in sorted(parent.rglob("*"))
        if f.is_file() and store not in f.resolve().parents
    }


@invariant(
    "CO-05",
    "A name from a pipeline's options cannot reach outside the store: a path out of it is refused or kept inside.",
)
def _confined(s: CodecSubject) -> None:
    c = s.codec()
    store = Path(c.store.path).resolve()
    elsewhere = store.parent / "elsewhere"
    elsewhere.mkdir(exist_ok=True)
    for name in ("../escape.jsonl", "../../escape2.jsonl", "sub/../../escape3.jsonl", str(elsewhere / "abs.jsonl")):
        before = _outside(c)
        try:
            c.encode([{"x": 1}], **s.opts(name))
        except Exception:  # noqa: BLE001  (refusing the name is allowed)
            pass
        assert _outside(c) == before, f"the name {name!r} wrote a file outside the store"


@invariant(
    "CO-06",
    "An artifact it cannot store is refused with a TypeError or ValueError: not a list, or a list with an element that is not JSON.",  # noqa: E501
)
def _refuses(s: CodecSubject) -> None:
    c = s.codec()
    bad = (
        s.shape.refused
        if s.shape
        else [
            ("a number", 5),
            ("None", None),
            ("a plain object", object()),
            ("a list with an object in it", [{"ok": 1}, {"bad": object()}]),
            ("a list with a set in it", [{"s": {1, 2}}]),
            ("a list with a bytes in it", [{"b": b"xx"}]),
        ]
    )
    for label, artifact in bad:
        try:
            c.encode(artifact)
        except (TypeError, ValueError):
            continue
        except Exception as exc:
            raise AssertionError(f"{label}: raised {type(exc).__name__}: {exc}, not TypeError or ValueError") from exc
        raise AssertionError(f"{label}: was accepted")


@invariant("CO-07", "A refused or failed encode leaves what was stored before as it was.")
def _atomic(s: CodecSubject) -> None:
    c = s.codec()
    kept = s.shape.kept if s.shape else [{"keep": i} for i in range(5)]
    read, write = _read(s, kept), _write(s)
    _writes(c, kept, **write)
    for label, artifact in (
        s.shape.failing
        if s.shape
        else (
            ("a number", 5),
            ("an element that is not JSON, after good ones", [{"ok": 1}, {"ok": 2}, {"bad": object()}]),
            ("an element that is not JSON, first", [{"bad": {1, 2}}, {"ok": 2}]),
        )
    ):
        try:
            c.encode(artifact, **write)
        except Exception:  # noqa: BLE001
            pass
        why = _differs(s, c.decode(**read), kept)
        assert why is None, f"after a failed encode of {label} the stored artifact is not the one before ({why})"


@invariant("CO-08", "Decoding what was never stored is an error, not an empty answer.")
def _missing(s: CodecSubject) -> None:
    c = s.codec()
    try:
        got = c.decode(**(s.shape.missing if s.shape else s.opts("never-written.jsonl")))
    except (OSError, LookupError, ValueError):
        return
    except Exception as exc:
        raise AssertionError(f"raised {type(exc).__name__}: {exc}, not a file, lookup or value error") from exc
    raise AssertionError(f"decode of nothing answered {got!r}")


@invariant("CO-09", "A damaged store is an error, not a shorter artifact: decode never returns what is left of it.")
def _damaged(s: CodecSubject) -> None:
    if s.damage is None:
        assert s.remote is not None, "the kit has no way to damage this store: no file to cut, no server to garble"
        return _damaged_server(s)
    for label, mode in (("truncated", "cut"), ("garbage", "garbage")):
        c = s.codec()
        art = s.shape.kept if s.shape else [{"a": 1}, {"b": 2}, {"c": 3}]
        _writes(c, art, **_write(s))
        s.damage(c, {"mode": mode})
        try:
            got = c.decode(**_read(s, art))
        except (ValueError, OSError):
            continue
        except Exception as exc:
            raise AssertionError(
                f"{label} store: raised {type(exc).__name__}: {exc}, not a ValueError or OSError"
            ) from exc
        raise AssertionError(f"{label} store: decode answered {got!r}")


def _damaged_server(s: CodecSubject) -> None:
    """A store that is a server is damaged on the wire: the fake server holds rows, then answers with a body cut inside
    a row or with something that is not rows. A codec that only pushes has nothing stored to damage and is not asked."""
    spans = _sdk_spans(60)
    server = FakeServer([_row(sp) for sp in spans])
    opts = dict(s.query_opts or {"session_id": "kit-session"})
    try:
        c = _server_codec(s, server)
        for label, mode in (("truncated", "cut"), ("garbage", "garbage")):
            server.mode = mode
            try:
                got = c.decode(**opts)
            except (ValueError, OSError):
                continue
            except Exception as exc:
                raise AssertionError(
                    f"{label} store: raised {type(exc).__name__}: {exc}, not a ValueError or OSError"
                ) from exc
            raise AssertionError(f"{label} store: decode answered {len(got)} span(s) of {len(spans)}")
    finally:
        server.stop()


@invariant("CO-10", "What it stores lives in the store, not in the codec: a new codec over the same store reads it.")
def _durable(s: CodecSubject) -> None:
    c = s.codec()
    art = s.shape.kept if s.shape else [{"kept": "in the store"}]
    _writes(c, art, **_write(s))
    again = type(c)(c.store)
    why = _differs(s, again.decode(**_read(s, art)), art)
    assert why is None, f"a second codec over the same store cannot read what the first wrote ({why})"


@invariant("CO-11", "It declares the artifact kind and the store type it serves.")
def _declared(s: CodecSubject) -> None:
    c = s.codec()
    for attr in ("artifact_kind", "store_type"):
        v = getattr(c, attr, None)
        assert isinstance(v, str) and v.strip() and v == v.strip().lower().replace(" ", "_"), (
            f"{attr} is {v!r}: a lower-case name is the key a pipeline finds the codec by"
        )


_PASSWORD = "Kit-Pa55w0rd-7f3a9c"
_TOKEN = "kit-tok3n-b81d2e"


def _with_secret(c: Any) -> Any:
    """A codec of the same class over the same store, which now holds a password and a token."""
    import dataclasses

    store = getattr(c, "store", None)
    assert dataclasses.is_dataclass(store), "the codec keeps no store spec (a dataclass) the kit can give a secret to"
    changes: dict[str, Any] = {"user": "kit-user", "password": _PASSWORD}
    uri = getattr(store, "uri", "")
    if uri:
        scheme, _, rest = uri.partition("://")
        changes["uri"] = f"{scheme}://kit-user:{_PASSWORD}@{rest.rstrip('/')}/?token={_TOKEN}&password={_PASSWORD}"
    try:
        return type(c)(dataclasses.replace(store, **changes))
    except TypeError as exc:
        raise AssertionError(f"the codec cannot be built over a store that holds a secret: {exc}") from exc


@invariant(
    "CO-12",
    "A store's password or token never appears in an error, a log line, a warning or a printout, "
    "whether the call works or fails.",
)
def _secrets_not_leaked(s: CodecSubject) -> None:
    import contextlib
    import io
    import logging
    import traceback
    import warnings

    c = _with_secret(s.codec())
    probe = s.shape.kept if s.shape else [{"a": 1}, {"b": [1, 2]}]
    shown: list[str] = []

    class Tap(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            text = self.format(record)
            if record.exc_info:
                text += "".join(traceback.format_exception(*record.exc_info))
            shown.append(f"log {record.name}: {text} {record.args!r}")

    root, tap = logging.getLogger(), Tap(logging.DEBUG)
    old_level = root.level
    root.setLevel(logging.DEBUG)
    root.addHandler(tap)
    out, err = io.StringIO(), io.StringIO()
    try:
        with (
            warnings.catch_warnings(record=True) as caught,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            warnings.simplefilter("always")
            calls: list[tuple[str, Callable[[], Any]]] = [
                ("encode", lambda: c.encode(probe, **s.opts("secret-probe"), **_write(s))),
                ("encode of a bad artifact", lambda: c.encode(object(), **s.opts("secret-probe"))),
                ("encode of nothing", lambda: c.encode(None, **s.opts("secret-probe"))),
                ("decode", lambda: c.decode(**s.opts("secret-probe"), **_read(s, probe))),
                ("decode of a store that holds nothing", lambda: c.decode(**s.opts("absent"))),
            ]
            for label, call in calls:
                try:
                    call()
                except NotImplementedError:
                    continue
                except BaseException as exc:  # noqa: BLE001  (an error is allowed; what it says is checked)
                    chain, seen = [], set()
                    while exc is not None and id(exc) not in seen:
                        seen.add(id(exc))
                        chain.append("".join(traceback.format_exception(type(exc), exc, None)) + repr(exc.args))
                        exc = exc.__cause__ or exc.__context__
                    shown.append(f"error of {label}: " + " <- ".join(chain))
            shown += [f"printout: {repr(c)} {c!s}"]
            shown += [f"warning: {w.message}" for w in caught]
    finally:
        root.removeHandler(tap)
        root.setLevel(old_level)
    shown += [f"stdout: {out.getvalue()}", f"stderr: {err.getvalue()}"]
    for text in shown:
        for secret, what in ((_PASSWORD, "password"), (_TOKEN, "token")):
            assert secret not in text, f"the store's {what} appears in: {text[:300]}"


_BASE_NS = 1_700_000_000_000_000_000


def _sdk_spans(count: int) -> list[dict]:
    """Spans as an OTel SDK writes them (one trace, a chain of parents), with the identity a push needs."""
    import datetime

    spans = []
    for i in range(count):
        start = datetime.datetime.fromtimestamp((_BASE_NS // 1_000_000_000) + i, tz=datetime.UTC)
        spans.append(
            {
                "name": f"span-{i:04d}",
                "context": {"trace_id": "0x" + f"{7:032x}", "span_id": "0x" + f"{i + 1:016x}", "trace_state": "[]"},
                "kind": "SpanKind.INTERNAL",
                "parent_id": ("0x" + f"{i:016x}") if i else None,
                "start_time": start.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z",
                "end_time": (start + datetime.timedelta(milliseconds=5)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z",
                "status": {"status_code": "OK"},
                "attributes": {"application_id": "kit-app", "session.id": "kit-session", "n": i},
                "events": [],
                "links": [],
                "resource": {"attributes": {"service.name": "kit-app"}, "schema_url": ""},
            }
        )
    return spans


class FakeServer:
    """A loopback server that is an OTLP collector (``POST /v1/traces``) and a ClickHouse (``GET /?query=``) in one.

    ``post_status`` is the status it answers a push with; ``rows`` are the ClickHouse rows it serves; ``mode`` says how
    it answers a query: ``ok``, ``denied`` (401), ``garbage`` (not rows), ``cut`` (the body ends inside a row), ``down``
    (it is not listening). What it was sent is in ``posts`` (the decoded JSON bodies) and ``queries`` (the SQL).
    """

    def __init__(self, rows: list[dict] | None = None) -> None:
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlparse

        self.posts: list[dict] = []
        self.queries: list[str] = []
        self.rows = rows or []
        self.post_status = 200
        self.mode = "ok"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                return None

            def _send(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    outer.posts.append({"path": self.path, "json": json.loads(body)})
                except ValueError:
                    outer.posts.append({"path": self.path, "json": None})
                self._send(outer.post_status, b"{}")

            def do_GET(self) -> None:  # noqa: N802
                sql = parse_qs(urlparse(self.path).query).get("query", [""])[0]
                outer.queries.append(sql)
                if outer.mode == "denied":
                    return self._send(401, b"Authentication failed")
                lines = [json.dumps(r) for r in outer.rows]
                if outer.mode == "garbage":
                    return self._send(200, b"<html>not rows</html>")
                body = ("\n".join(lines) + "\n").encode()
                if outer.mode == "cut":
                    body = body[: len(body) // 2]
                self._send(200, body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="kit-codec-server")
        self._thread.start()

    def pushed_spans(self) -> list[dict]:
        out = []
        for post in self.posts:
            for resource in (post["json"] or {}).get("resourceSpans", []):
                for scope in resource.get("scopeSpans", []):
                    out.extend(scope.get("spans", []))
        return out

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _row(span: dict) -> dict:
    """The ClickHouse row of an SDK span."""
    import datetime

    start = datetime.datetime.strptime(span["start_time"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=datetime.UTC)
    ns = int(start.timestamp()) * 1_000_000_000 + start.microsecond * 1000
    return {
        "StartNs": ns,
        "Duration": 5_000_000,
        "TraceId": span["context"]["trace_id"][2:],
        "SpanId": span["context"]["span_id"][2:],
        "ParentSpanId": (span["parent_id"] or "")[2:],
        "SpanName": span["name"],
        "SpanKind": "Internal",
        "ServiceName": "kit-app",
        "ResourceAttributes": {"service.name": "kit-app"},
        "SpanAttributes": {k: str(v) for k, v in span["attributes"].items()},
        "StatusCode": "Ok",
    }


def _server_codec(s: CodecSubject, server: FakeServer) -> Any:
    assert s.remote is not None, "the codec declares a server store and the kit has none to give it"
    return s.remote(server.url)


@invariant(
    "CO-13",
    "Pushed to a server (a collector on a loopback port): every span arrives once and whole, in batches; a server "
    "that refuses, or is gone, is an error and not a quiet success.",
)
def _push_to_server(s: CodecSubject) -> None:
    server = FakeServer()
    try:
        c = _server_codec(s, server)
        spans = _sdk_spans(450)
        c.encode(copy.deepcopy(spans), batch_size=200)
        got = server.pushed_spans()
        assert len(got) == len(spans), f"{len(got)} spans arrived of {len(spans)} pushed"
        by_id = {g["spanId"]: g for g in got}
        assert len(by_id) == len(spans), "a span arrived twice or not at all"
        for sp in spans:
            hit = by_id.get(sp["context"]["span_id"][2:])
            assert hit is not None, f"the span {sp['name']} never arrived"
            assert hit["name"] == sp["name"] and hit["traceId"] == sp["context"]["trace_id"][2:], (
                f"the span {sp['name']} arrived changed: {hit['name']!r}, trace {hit['traceId']!r}"
            )
            assert hit.get("parentSpanId", "") == (sp["parent_id"] or "")[2:], f"{sp['name']} lost its parent"
        assert len(server.posts) >= 3, f"450 spans in batches of 200 were sent in {len(server.posts)} request(s)"
        for post in server.posts:
            assert post["path"].endswith("/v1/traces"), f"a push went to {post['path']}"
            assert sum(len(sc["spans"]) for r in post["json"]["resourceSpans"] for sc in r["scopeSpans"]) <= 200, (
                "a batch is larger than the batch size asked for"
            )
        server.post_status = 500
        try:
            c.encode(copy.deepcopy(spans[:3]))
        except Exception:  # noqa: BLE001  (any error: what matters is that the failure is not swallowed)
            pass
        else:
            raise AssertionError("a server that answered 500 to every push was taken for a success")
        server.stop()
        try:
            c.encode(copy.deepcopy(spans[:3]))
        except Exception:  # noqa: BLE001
            pass
        else:
            raise AssertionError("a server that is gone was taken for a success")
    finally:
        server.stop()


@invariant(
    "CO-14",
    "Queried from a server (a ClickHouse on a loopback port): the rows come back as spans, all and in order, "
    "the session asked for is put into the query as text and never as SQL, and a refusal, an answer that is not "
    "rows, a body cut short and a server that is gone are errors, never a shorter result.",
)
def _query_a_server(s: CodecSubject) -> None:
    spans = _sdk_spans(60)
    server = FakeServer([_row(sp) for sp in spans])
    opts = dict(s.query_opts or {"session_id": "kit-session"})
    key = next(iter(opts))
    try:
        c = _server_codec(s, server)
        got = c.decode(**opts)
        assert [g["name"] for g in got] == [sp["name"] for sp in spans], (
            f"{len(got)} span(s) came back of {len(spans)} the server held, or not in order"
        )
        for g, sp in zip(got, spans, strict=True):
            assert g["context"]["span_id"].lower().endswith(sp["context"]["span_id"][2:]), f"{sp['name']}: wrong id"
            assert (g.get("parent_id") or "").lower().endswith((sp["parent_id"] or "")[2:]), f"{sp['name']}: parent"
            assert g["attributes"].get("session.id") == "kit-session", f"{sp['name']}: attributes lost"
        assert any("kit-session" in q for q in server.queries), "the session asked for is not in the query"
        hostile = "x' OR '1'='1"
        server.queries.clear()
        try:
            c.decode(**{**opts, key: hostile})
        except Exception:  # noqa: BLE001  (an error is allowed; what was sent is checked)
            pass
        for sql in server.queries:
            assert "x' OR '1'='1" not in sql, f"the session text changed the query: {sql[:200]}"
        for mode in ("denied", "garbage", "cut"):
            server.mode = mode
            try:
                got = c.decode(**opts)
            except Exception:  # noqa: BLE001
                continue
            raise AssertionError(f"a server that answered {mode!r} gave {len(got)} span(s), not an error")
        server.mode = "ok"
        server.stop()
        try:
            got = c.decode(**opts)
        except Exception:  # noqa: BLE001
            pass
        else:
            raise AssertionError(f"a server that is gone gave {len(got)} span(s), not an error")
    finally:
        server.stop()


# ---- a knowledge graph in a Neo4j that lives in the kit ----------------------------------------------------------


def _kg_doc(session: str, nodes: int, *, bad: Any = None) -> dict:
    """A KG document of one session: a Session node, ``nodes`` calls with nested, unicode and numeric values, and an
    edge from the session to each of them. ``bad`` is a value put on one more node to make the document unstorable."""
    body: list[dict] = [{"id": session, "node_type": "Session", "sessionId": session}]
    edges: list[dict] = []
    for i in range(nodes):
        node = {
            "id": f"{session}/call-{i}",
            "node_type": "AgentCall",
            "agentId": "agent-a",
            "callId": f"call-{i}",
            "meta": {"k": [i, 2.5, True, "s", {"c": []}], "d": {}},
            "text": f'é日本\n\t"quote" \\ 😀 {i}',
            "count": 2**62 + i,
            "ratio": i / 3,
            "flag": bool(i % 2),
            "empty": "",
            "items": [],
        }
        body.append(node)
        edges.append({"from_id": session, "to_id": node["id"], "edge_type": "contains", "order": i, "note": "n"})
    if bad is not None:
        body.append({"id": f"{session}/bad", "node_type": "AgentCall", "bad": bad})
    return {"nodes": body, "edges": edges}


def _kg_session(doc: Any) -> str:
    return next(n["sessionId"] for n in doc["nodes"] if n.get("node_type") == "Session")


def _kg_differs(got: Any, want: dict) -> str | None:
    """A graph that comes back from the store is the one that was stored: the same nodes and edges and every value of
    each; what the store adds on its own (the session, the app, the block) is allowed, a missing value is not."""
    if not isinstance(got, dict) or not isinstance(got.get("nodes"), list) or not isinstance(got.get("edges"), list):
        return f"a {type(got).__name__}, not a graph"
    ids = [n.get("id") for n in got["nodes"]]
    if sorted(map(str, ids)) != sorted(str(n["id"]) for n in want["nodes"]):
        return f"{len(ids)} node(s) came back of {len(want['nodes'])} stored, or not the same ones"
    by_id = {n["id"]: n for n in got["nodes"]}
    for n in want["nodes"]:
        for key, value in n.items():
            if by_id[n["id"]].get(key) != value:
                return f"node {n['id']}: {key} is {by_id[n['id']].get(key)!r}, not {value!r}"
    key = lambda e: (e["from_id"], e["to_id"], e["edge_type"])  # noqa: E731
    if sorted(map(key, got["edges"])) != sorted(map(key, want["edges"])):
        return f"{len(got['edges'])} edge(s) came back of {len(want['edges'])} stored, or not the same ones"
    by_edge = {key(e): e for e in got["edges"]}
    for e in want["edges"]:
        for k, value in e.items():
            if by_edge[key(e)].get(k) != value:
                return f"edge {key(e)}: {k} is {by_edge[key(e)].get(k)!r}, not {value!r}"
    return None


def _kg_tamper(got: dict) -> None:
    for n in got["nodes"]:
        for value in n.values():
            if isinstance(value, dict):
                value["late"] = 1
                value.setdefault("k", []).append("late")
            elif isinstance(value, list):
                value.append("late")
    got["nodes"].append({"id": "extra", "node_type": "AgentCall"})
    got["nodes"][0].clear()
    got["edges"].clear()


def _graph_subject(cls: type, plugin_name: str, params: dict) -> CodecSubject:
    """A graph codec over a Neo4j driver that is in the kit: while the codec runs, ``neo4j.GraphDatabase.driver`` is
    :class:`~mas.testkit.contracts.fake_neo4j.FakeNeo4j`, one graph per store. What the codec stores is a KG document
    and it asks for one session back, so the artifacts, the way to ask and what 'the same' means are the graph's own;
    its pipelines replace a session with ``clear_run`` (a plain push merges), so that is how a later encode replaces
    an earlier one here."""
    import itertools
    from urllib.parse import urlparse

    from mas.lab.infra.datastore import DatastoreSpec
    from mas.testkit.contracts.fake_neo4j import FakeNeo4j, patched

    counter = itertools.count()

    def make() -> Any:
        server = FakeNeo4j()

        class Faked(cls):  # type: ignore[valid-type, misc]
            _kit_server = server

            def encode(self, artifact: Any, **opts: Any) -> None:
                with patched(server):
                    return super().encode(artifact, **opts)

            def decode(self, **opts: Any) -> Any:
                with patched(server):
                    return super().decode(**opts)

        store = DatastoreSpec(type="neo4j", uri=f"bolt://kit-{next(counter)}.invalid:7687", database="default")
        return Faked(store, **params)

    def damage(c: Any, opts: dict) -> None:
        host = urlparse(c.store.uri).hostname
        hit = c._kit_server.damage(host, c.store.database, opts["mode"])
        assert hit, "the kit found no stored value to damage"

    kept = _kg_doc("kit/kept", 5)
    shape = Shape(
        samples=[
            ("a session alone", _kg_doc("kit/alone", 0)),
            ("one call with nested, unicode, big and empty values", _kg_doc("kit/one", 1)),
            ("many calls, in several batches", _kg_doc("kit/many", 450)),
        ],
        read=lambda a: {"session_id": _kg_session(a)},
        differs=_kg_differs,
        tamper=_kg_tamper,
        refused=[
            ("a number", 5),
            ("None", None),
            ("a plain object", object()),
            ("a list, not a document", [{"id": "x", "node_type": "Session"}]),
            ("a node with an object in it", _kg_doc("kit/refused", 1, bad=object())),
            ("a node with a set in it", _kg_doc("kit/refused", 1, bad={1, 2})),
            ("a node with a bytes in it", _kg_doc("kit/refused", 1, bad=b"xx")),
        ],
        failing=[
            ("a number", 5),
            ("a node that is not JSON, after good ones", _kg_doc("kit/kept", 7, bad=object())),
            ("a node that is not JSON, in a document of its own", {"nodes": [{"id": "kit/kept/b", "bad": {1}}]}),
        ],
        versions=(_kg_doc("kit/replace", 20), _kg_doc("kit/replace", 1)),
        kept=kept,
        write={"clear_run": True},
        empty=_kg_doc("kit/replace", 0),
    )
    return CodecSubject(make, plugin_name, damage=damage, query_opts=None, shape=shape, plugin=cls)


def subject_for(cls: type, plugin_name: str, params: dict) -> CodecSubject:
    """The subject of a registered codec: a filesystem codec over a new folder, a push one over an address nothing
    listens on (it is only built, never sent to). The name is the registered one with ``-`` or ``_``."""
    from mas.lab.infra.datastore import DatastoreSpec

    name = plugin_name.replace("-", "_")

    def damage(file: str) -> Callable[[Any, dict], None]:
        def run(c: Any, opts: dict) -> None:
            f = Path(c.store.path) / file
            data = f.read_bytes()
            f.write_bytes(data[: len(data) // 2] if opts["mode"] == "cut" else b"\x00garbage{{{\n")

        return run

    def filesystem() -> Any:
        tmp = Path(tempfile.mkdtemp(prefix="mas-kit-codec-"))
        atexit.register(shutil.rmtree, tmp, ignore_errors=True)
        return cls(DatastoreSpec(type="filesystem", path=str(tmp / "store")), **params)

    def push() -> Any:
        return cls(DatastoreSpec(type="x", uri="http://127.0.0.1:9"), **params)

    def at(url: str) -> Any:
        return cls(DatastoreSpec(type=name.rsplit("_", 1)[-1], uri=url, database="default"), **params)

    if name == "events_filesystem":
        return CodecSubject(filesystem, plugin_name, damage("events.jsonl"), plugin=cls)
    if name == "otel_traces_filesystem":
        return CodecSubject(filesystem, plugin_name, damage("otel_spans.jsonl"), plugin=cls)
    if name in ("otel_traces_otlp", "otel_traces_clickhouse"):
        return CodecSubject(push, plugin_name, remote=at, query_opts={"session_id": "kit-session"}, plugin=cls)

    if name == "kg_neo4j":
        return _graph_subject(cls, plugin_name, params)

    def unknown() -> Any:
        raise AssertionError(f"{plugin_name} is not built by the kit: add the store it needs to subject_for")

    return CodecSubject(unknown, plugin_name, plugin=cls)


def run_invariants(subject: CodecSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("codec", declared(subject)))


class CodecConformance:
    """Pytest mixin: subclass it, set ``make`` (a function building a codec over an empty store), and every invariant of
    the contract of the codec class it builds runs."""

    make: Callable[[], Any] | None = None
    plugin_name: str = "codec"
    damage: Callable[[Any, dict], None] | None = None
    remote: Callable[[str], Any] | None = None
    query_opts: dict[str, Any] | None = None

    def _subject(self) -> CodecSubject:
        cls = type(self).__dict__
        assert cls.get("make") is not None, "set make"
        return CodecSubject(cls["make"], self.plugin_name, cls.get("damage"), cls.get("remote"), cls.get("query_opts"))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        why = Applies("codec", declared(subject)).outside(inv_id)
        if why:
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
