#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The artifact type conformance kit.

An artifact type names a thing a run leaves behind (a trace, a metrics file, a plot) and says where it is written,
in which format, and whether a live stream carries it. The lab writes the file where the type says and serves it at
the address the type gives, so a type that points outside the run folder, or a stream that is not declared, writes
or serves the wrong thing. This kit asks what the lab relies on: the description of a type is complete, its path is
a relative template of the known folders and cannot leave them, its format is a known one, a realtime type names its
stream and a type with a stream is realtime, reading it twice gives the same answer and an answer the caller may
change, the address of the type refuses a name that would escape, the identity of an artifact survives a round trip,
and an artifact stream of this name keeps what was appended, gives the same digest for the same records and is
closed by its seal.

Run it from the command line, ``mas-ctl verify --plugin artifact trace``, or in pytest::

    class TestMyType(ArtifactConformance):
        type_name = "my_type"

The subject's ``make()`` answers the description of the type, a dict.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

FOLDERS = ("{run_dir}", "{level_dir}")
FORMATS = ("json", "jsonl", "csv", "png", "svg", "html", "txt", "md", "yaml", "parquet")
COORDINATES = {"experiment": "exp", "scenario": "scn", "test": "tst", "run": "r1"}


def _schema_dir() -> Any:
    from mas.lab.schemas.paths import lab_schema_dir

    return lab_schema_dir()


def _default_uri() -> Callable[..., str]:
    from mas.lab.lab.config.artifact_types import artefact_uri

    return artefact_uri


def _default_parse() -> Callable[..., dict]:
    from mas.lab.lab.config.artifact_types import parse_artefact_uri

    return parse_artefact_uri


def _default_address() -> Callable[..., str]:
    from mas.lab.lab.config.artifact_types import artefact_address

    return artefact_address


@dataclass
class ArtifactSubject:
    make: Callable[[], dict[str, Any]]
    name: str
    uri: Callable[..., str] = field(default_factory=_default_uri)
    parse: Callable[..., dict] = field(default_factory=_default_parse)
    address: Callable[..., str] = field(default_factory=_default_address)
    stream: Callable[[str], Any] = field(default=lambda name: _stream(name))
    schema_dir: Callable[[], Any] = field(default=lambda: _schema_dir())
    """The folder the ``schema`` of a type is relative to."""
    persist: Callable[..., Any] | None = None
    """The sink that writes a sealed stream to its file: ``persist(stream, dest, fmt)``; the lab's own by default."""
    digest_of: Callable[[list[dict]], str] | None = None
    """The digest of a list of records as the stream computes it; the lab's own by default."""

    def info(self) -> dict[str, Any]:
        got = self.make()
        assert isinstance(got, dict) and got, f"the type {self.name!r} has no description"
        return got


@invariant("AR-01", "The description of a type has a path, a format, a description and the address template.")
def _shape(s: ArtifactSubject) -> None:
    info = s.info()
    for key in ("path", "format", "description", "address"):
        value = info.get(key)
        assert isinstance(value, str) and value.strip(), f"{s.name}: {key} is {value!r}, not a text"
    assert "{name}" in info["address"], f"{s.name}: the address {info['address']!r} has no place for the name"


@invariant("AR-02", "The path is a template of the known folders and stays under them: relative, no .. and no link.")
def _path_confined(s: ArtifactSubject) -> None:
    path = s.info()["path"]
    assert any(path.startswith(f + "/") for f in FOLDERS), f"{s.name}: the path {path!r} does not start in {FOLDERS}"
    assert "\\" not in path and "\x00" not in path, f"{s.name}: the path {path!r} holds a backslash or a NUL"
    tail = path.split("/", 1)[1]
    assert not tail.startswith("/"), f"{s.name}: the path {path!r} is absolute after its folder"
    assert ".." not in tail.split("/") and "" not in tail.split("/"), f"{s.name}: the path {path!r} leaves its folder"
    holes = set(re.findall(r"\{([^}]*)\}", path))
    assert holes <= {"run_dir", "level_dir", "name"}, f"{s.name}: the path {path!r} uses unknown fields {holes}"


@invariant("AR-03", "The format is a known one and agrees with the end of the path.")
def _format(s: ArtifactSubject) -> None:
    info = s.info()
    fmt, path = info["format"], info["path"]
    assert fmt in FORMATS, f"{s.name}: the format {fmt!r} is not one of {FORMATS}"
    if "{name}" not in path.rsplit("/", 1)[-1]:
        assert path.endswith("." + fmt), f"{s.name}: the format {fmt!r} does not match the file {path!r}"


@invariant("AR-04", "A type with a stream is realtime and a realtime type names its stream.")
def _realtime(s: ArtifactSubject) -> None:
    info = s.info()
    stream, realtime = info.get("stream"), info.get("realtime", False)
    assert realtime in (True, False), f"{s.name}: realtime is {realtime!r}"
    if stream is not None:
        assert isinstance(stream, str) and stream.strip(), f"{s.name}: the stream is {stream!r}"
        assert realtime is True, f"{s.name}: has the stream {stream!r} and is not realtime"
    if realtime:
        assert stream, f"{s.name}: is realtime and names no stream"
    if info.get("plot") is not None:
        assert isinstance(info["plot"], str) and info["plot"].strip(), f"{s.name}: the plot is {info['plot']!r}"
        assert realtime, f"{s.name}: names a plot and is not realtime"


@invariant("AR-05", "Reading the type twice gives the same answer, and an answer the caller changes does not leak.")
def _stable(s: ArtifactSubject) -> None:
    first = copy.deepcopy(s.info())
    assert s.info() == first, f"{s.name}: two reads answered differently"
    got = s.info()
    got["path"] = "{run_dir}/changed.json"
    got["extra"] = 1
    assert s.info() == first, f"{s.name}: a change to an answer was seen by the next reader"


@invariant("AR-06", "The address refuses a name that would escape and keeps an ordinary one in its own segment.")
def _address(s: ArtifactSubject) -> None:
    coords = {"library": "lib", **COORDINATES}
    ok = s.address(s.name, coords)
    assert ok.endswith("/" + s.name) and ok.startswith("/api/artefacts/"), f"{s.name}: the address is {ok!r}"
    assert ok.count("/") == 8, f"{s.name}: the address {ok!r} does not hold one segment per coordinate"
    for bad in ("a/b", "..", "../x", "a\\b", "."):
        for place in ("name", "run"):
            args = (bad, coords) if place == "name" else (s.name, {**coords, "run": bad})
            try:
                got = s.address(*args)
            except ValueError:
                continue
            raise AssertionError(f"{s.name}: the {place} {bad!r} was accepted into the address {got!r}")


@invariant("AR-07", "The identity of an artifact survives a round trip and a name is not taken for a coordinate.")
def _uri(s: ArtifactSubject) -> None:
    uri = s.uri(s.name, {**COORDINATES, "attempt": 2})
    got = s.parse(uri)
    expect = {"name": s.name, **COORDINATES, "attempt": "2"}
    assert got == expect, f"{s.name}: {uri!r} was read back as {got}"
    assert s.uri(s.name, COORDINATES) == s.uri(s.name, dict(COORDINATES)), f"{s.name}: the identity is not stable"
    other = s.uri(s.name, {**COORDINATES, "run": "r2"})
    assert other != s.uri(s.name, COORDINATES), f"{s.name}: two runs have the same identity"
    for text in ("", "nothing", "artifact://", "artifact://a/b", "file://e/s/t/r/n"):
        assert s.parse(text) == {}, f"{s.name}: {text!r} was read as an identity: {s.parse(text)}"


def _stream(name: str):
    from mas.lab.benchmark.pipeline.artifact import Artifact, get_artifact_type
    from mas.lab.benchmark.pipeline.keys import run_key_from_parts

    key = run_key_from_parts(experiment="e", scenario="s", item="t", run="r", attempt=1)
    return Artifact(name=name, key=key, spec=get_artifact_type(name))


@invariant(
    "AR-08",
    "A stream of this type keeps what was appended, answers a copy of the list, and gives one digest per record set.",
)
def _stream_keeps(s: ArtifactSubject) -> None:
    try:
        a, b = s.stream(s.name), s.stream(s.name)
    except ImportError as exc:
        raise NotChecked(f"the lab pipeline is not importable: {exc}") from exc
    rows = [{"kind": "node", "id": "n1", "v": 1}, {"kind": "node", "id": "n2", "v": 2}]
    for art in (a, b):
        art.channel = None
        for row in rows:
            art.append(dict(row))
    assert a.records() == b.records() == rows, f"{s.name}: the stream holds {a.records()}, not what was appended"
    assert a.seal() == b.seal() != "", f"{s.name}: the same records have two digests, or none"
    a.records().append({"x": 1})
    assert a.records() == rows, f"{s.name}: a change to the list it answered reached the stream"


@invariant(
    "AR-09", "An artifact is closed by its seal: nothing is appended after it and a stream is read once it is sealed."
)
def _stream_seals(s: ArtifactSubject) -> None:
    try:
        art = s.stream(s.name)
    except ImportError as exc:
        raise NotChecked(f"the lab pipeline is not importable: {exc}") from exc
    art.append({"kind": "node", "id": "n1"})
    art.seal()
    assert art.sealed, f"{s.name}: a sealed stream says it is not"
    try:
        art.append({"kind": "node", "id": "n2"})
    except RuntimeError:  # ArtifactError is one
        return
    raise AssertionError(f"{s.name}: a record was appended after the seal")


@invariant(
    "AR-10",
    "The identity refuses a name or a coordinate that could be mistaken for another field (a slash, a #, a dot "
    "segment, a backslash), or reads it back as exactly what was given.",
)
def _uri_confined(s: ArtifactSubject) -> None:
    base = {**COORDINATES, "attempt": 2}
    hostile = ("a/b", "..", "../x", "a#2", "a\\b", "x/../../y", "a b\n", " ")
    cases = [(bad, base, "name") for bad in hostile]
    for key in COORDINATES:
        cases += [(s.name, {**base, key: bad}, key) for bad in ("r/1", "r#9", "..", "a/../b", "x\\y")]
    for name, ref, what in cases:
        try:
            uri = s.uri(name, ref)
        except ValueError:
            continue
        got = s.parse(uri)
        expect = {"name": name.strip(), **{k: str(v) for k, v in ref.items()}}
        if what == "name" and not name.strip():
            continue
        assert got == expect, (
            f"{s.name}: the {what} {(name if what == 'name' else ref[what])!r} was accepted into {uri!r}, "
            f"which reads back as {got}, not as {expect}"
        )


@invariant(
    "AR-11",
    "The schema a type names is a file inside the schema folder, a valid JSON schema that takes an object of "
    "its own kind apart from an empty, a foreign or a non-object record.",
)
def _schema_validates(s: ArtifactSubject) -> None:
    import json
    from pathlib import Path

    try:
        import jsonschema
    except ImportError as exc:
        raise NotChecked("jsonschema is not installed") from exc
    schema_name = s.info().get("schema")
    if not schema_name:
        raise NotChecked("the type names no schema")
    assert isinstance(schema_name, str) and schema_name.strip(), f"{s.name}: the schema is {schema_name!r}"
    assert not Path(schema_name).is_absolute() and ".." not in Path(schema_name).parts, (
        f"{s.name}: the schema {schema_name!r} leaves the schema folder"
    )
    root = Path(s.schema_dir()).resolve()
    file = (root / schema_name).resolve()
    assert root in file.parents and file.is_file(), f"{s.name}: the schema file {schema_name!r} is not in {root}"
    try:
        schema = json.loads(file.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise AssertionError(f"{s.name}: the schema {schema_name!r} is not JSON: {exc}") from exc
    try:
        jsonschema.Draft7Validator.check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise AssertionError(f"{s.name}: the schema {schema_name!r} is not a valid JSON schema: {exc.message}") from exc
    validator = jsonschema.Draft7Validator(schema)
    required = schema.get("required") or []
    assert schema.get("type") == "object" and (required or schema.get("properties")), (
        f"{s.name}: the schema {schema_name!r} does not say what a record is (no object type, no field)"
    )
    for label, record in (("a number", 7), ("a list", []), ("nothing", None), ("a text", "x"), ("a list of one", [{}])):
        assert not validator.is_valid(record), f"{s.name}: the schema accepts {label} as a record"
    if required:
        assert not validator.is_valid({}), f"{s.name}: the schema accepts an empty record though it requires {required}"
        assert not validator.is_valid({"unrelated": 1}), f"{s.name}: the schema accepts a record without {required}"


_ROWS = [{"kind": "node", "id": "n1", "v": 1, "tags": ["a"]}, {"kind": "node", "id": "n2", "v": 2, "tags": ["b"]}]


@invariant(
    "AR-12",
    "A stream holds its own copy of its records: a record the caller changes, before or after it reads them, does "
    "not change the stream, and what the stream holds still gives the digest it sealed.",
)
def _record_aliasing(s: ArtifactSubject) -> None:
    try:
        art = s.stream(s.name)
        from mas.lab.benchmark.pipeline.persist import digest_of_records
    except ImportError as exc:
        raise NotChecked(f"the lab pipeline is not importable: {exc}") from exc
    digest_of = s.digest_of or digest_of_records
    art.channel = None
    given = [copy.deepcopy(row) for row in _ROWS]
    for row in given:
        art.append(row)
    for row in given:  # the caller keeps its own record and edits it
        row["v"] = 99
        row["tags"].append("edited-by-the-caller")
    held = art.records()
    assert held == _ROWS, f"{s.name}: a record the caller changed after appending it changed in the stream: {held}"
    for rec in held:  # the caller edits what it was answered
        rec["id"] = "edited-by-the-reader"
        rec["tags"].append("edited-by-the-reader")
    assert art.records() == _ROWS, f"{s.name}: a record changed by a reader of the stream changed in the stream"
    sealed = art.seal()
    assert digest_of(art.records()) == sealed, (
        f"{s.name}: the records the stream holds do not give the digest it sealed"
    )


def _record_file(path: Any, fmt: str) -> list[Any]:
    import csv
    import json

    text = path.read_text(encoding="utf-8")
    if fmt == "json":
        value = json.loads(text)
        return value if isinstance(value, list) else [value]
    if fmt == "jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return list(csv.DictReader(text.splitlines()))


@invariant(
    "AR-13",
    "The file of the type is written where the type says, under the run folder, in the format it says: a sealed "
    "stream written by the lab's own sink leaves a readable file at the declared path that holds its records.",
)
def _path_exists_on_disk(s: ArtifactSubject) -> None:
    import tempfile
    from pathlib import Path

    info = s.info()
    fmt = str(info.get("format") or "")
    if fmt not in ("json", "jsonl", "csv"):
        raise NotChecked(f"a {fmt!r} file is written by a step that draws it, not by the stream sink")
    try:
        art = s.stream(s.name)
        persist = s.persist
        if persist is None:
            from mas.lab.benchmark.pipeline.persist import persist_artifact as persist
    except ImportError as exc:
        raise NotChecked(f"the lab pipeline is not importable: {exc}") from exc
    if getattr(art.spec, "persist", "") == "never":
        raise NotChecked("the type says its stream is never persisted")
    art.channel = None
    for row in _ROWS:
        art.append(copy.deepcopy(row))
    art.seal()
    with tempfile.TemporaryDirectory(prefix="mas-kit-run-") as tmp:
        run = Path(tmp).resolve()
        template = str(info.get("path") or "")
        dest = run / template.replace("{run_dir}", ".").replace("{level_dir}", ".")
        written = persist(art, dest, fmt)
        assert written is not None, f"{s.name}: the sink wrote nothing for a type that declares a file"
        assert Path(written).resolve() == dest.resolve(), f"{s.name}: the file was written at {written}, not at {dest}"
        assert dest.is_file(), f"{s.name}: the declared path {template} holds no file after the stream was persisted"
        assert run in dest.resolve().parents, f"{s.name}: the file {dest} is outside the run folder"
        held = art.records()
        if fmt == "json" and getattr(art.spec, "shape", "") == "value":
            held = held[:1]  # a value is one record, not a list
        found = _record_file(dest, fmt)
        assert len(found) == len(held), f"{s.name}: the {fmt} file holds {len(found)} records, the stream {len(held)}"
        if fmt != "csv":
            assert found == held, f"{s.name}: the {fmt} file holds {found}, not what the stream held"
        extra = sorted(f.relative_to(run).as_posix() for f in run.rglob("*") if f.is_file() and f != dest)
        assert not extra, f"{s.name}: the sink wrote files beside the declared one: {extra[:3]}"


def subject_for(cls: type, plugin_name: str, params: dict) -> ArtifactSubject:
    """The subject of a registered artifact type: what the library declares under its name, not a built class."""
    from mas.lab.lab.config.artifact_types import type_info

    return ArtifactSubject(lambda: type_info(plugin_name), plugin_name)


def run_invariants(subject: ArtifactSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class ArtifactConformance:
    """Pytest mixin: set ``type_name``, or override ``make_info``, and every invariant runs as a test."""

    type_name: str | None = None

    def make_info(self) -> dict[str, Any]:
        assert self.type_name is not None, "set type_name or override make_info"
        from mas.lab.lab.config.artifact_types import type_info

        return type_info(self.type_name)

    def _subject(self) -> ArtifactSubject:
        return ArtifactSubject(self.make_info, self.type_name or "type")

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
