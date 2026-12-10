#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The artifact kit is mutation-tested: each broken type turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path
from typing import Any

import pytest
from mas.lab.benchmark.pipeline.artifact import Artifact, ArtifactError
from mas.lab.lab.config import artifact_types as at
from mas.lab.lab.config.artifact_types import list_artifact_types
from mas.testkit.certify import known_findings
from mas.testkit.contracts.artifact import INVARIANTS, ArtifactConformance, ArtifactSubject, run_invariants, subject_for

GOOD = {
    "path": "{run_dir}/traces/good.jsonl",
    "format": "jsonl",
    "description": "A reference type.",
    "stream": "custom.good",
    "plot": "good",
    "realtime": True,
    "address": at.ADDRESS_TEMPLATE,
    "schema": "good.json",
}


def good() -> dict[str, Any]:
    return copy.deepcopy(GOOD)


def changed(**kw: Any):
    def make() -> dict[str, Any]:
        info = good()
        for key, value in kw.items():
            if value is None:
                info.pop(key, None)
            else:
                info[key] = value
        return info

    return make


class Shared:
    """One dict handed to every reader."""

    info = good()

    def __call__(self) -> dict[str, Any]:
        return self.info


class Drifting:
    n = 0

    def __call__(self) -> dict[str, Any]:
        type(self).n += 1
        return {**good(), "description": f"read {self.n}"}


def lax_address(name: str, ref: dict | None = None) -> str:
    return "/api/artefacts/" + "/".join(str((ref or {}).get(k) or "-") for k in at.COORD_KEYS) + f"/{name}"


def lossy_parse(uri: str) -> dict:
    return {k: v for k, v in at.parse_artefact_uri(uri).items() if k != "attempt"}


def loose_parse(uri: str) -> dict:
    return at.parse_artefact_uri(uri) or {"name": uri}


def strict_uri(name: str, ref: dict | None = None) -> str:
    """The identity as it should be: a separator, a # or a dot segment in a field is refused."""
    for value in (name, *(ref or {}).values()):
        text = str(value)
        if any(c in text for c in "/#\\") or ".." in text.split("."):
            raise ValueError(f"invalid identity field {text!r}")
    return at.artefact_uri(name, ref)


def same_uri(name: str, ref: dict | None = None) -> str:
    return strict_uri(name, {k: v for k, v in (ref or {}).items() if k != "run"})


SCHEMA_DIR = Path(tempfile.mkdtemp(prefix="mas-kit-schemas-"))
for _name, _text in {
    "good.json": '{"type": "object", "required": ["id", "n"], '
    '"properties": {"id": {"type": "string"}, "n": {"type": "integer"}}}',
    "notjson.json": "{nope",
    "invalid.json": '{"type": "objekt"}',
    "acceptall.json": "{}",
    "norequired.json": '{"type": "object"}',
    "listy.json": '{"type": ["object", "array"], "required": ["id"], "properties": {"id": {}}}',
}.items():
    (SCHEMA_DIR / _name).write_text(_text)


def with_schema(name: str):
    return {"make": changed(schema=name), "schema_dir": lambda: SCHEMA_DIR}


def stream_of(spec_mode: str = "append", sealed_ok: bool = False, digest: str = "fixed", copies: bool = True):
    def build(name: str):
        art = at_stream(name)
        if sealed_ok:
            art.append = lambda rec: Artifact.append(art, rec)  # noqa: E731
            art._sealed_original = art.seal

            def seal() -> str:
                art._sealed_original()
                art._sealed = False
                return art._digest

            art.seal = seal
        if not copies:
            art.records = lambda: art._records  # noqa: E731
        return art

    return build


class CopyingArtifact(Artifact):
    """The lab's stream, holding copies: what a caller appends or reads is not the stream's own record."""

    def _append_records(self, records):
        super()._append_records(copy.deepcopy(records))

    def records(self):
        return copy.deepcopy(super().records())


class AliasesTheCaller(CopyingArtifact):
    """Keeps the very dict the caller appended."""

    def _append_records(self, records):
        Artifact._append_records(self, records)


class HandsOutItsRecords(CopyingArtifact):
    """Answers a new list of its own dicts: a caller that edits a record edits the stream."""

    def records(self):
        return Artifact.records(self)


def at_stream(name: str):
    from mas.lab.benchmark.pipeline.artifact import get_artifact_type
    from mas.lab.benchmark.pipeline.keys import run_key_from_parts

    return CopyingArtifact(
        name=name,
        key=run_key_from_parts(experiment="e", scenario="s", item="t", run="r", attempt=1),
        spec=get_artifact_type(name),
    )


class Divergent:
    """Two streams of one type that do not give the same digest for the same records."""

    n = 0

    def __call__(self, name: str):
        art = at_stream(name)
        Divergent.n += 1
        mine, original = Divergent.n, art.seal
        art.seal = lambda: original() + str(mine)
        return art


def subject(make, **kw: Any) -> ArtifactSubject:
    kw.setdefault("stream", at_stream)
    return ArtifactSubject(make, "good", **kw)


def stream_class(cls: type):
    def build(name: str):
        from mas.lab.benchmark.pipeline.artifact import get_artifact_type
        from mas.lab.benchmark.pipeline.keys import run_key_from_parts

        key = run_key_from_parts(experiment="e", scenario="s", item="t", run="r", attempt=1)
        return cls(name=name, key=key, spec=get_artifact_type(name))

    return build


def persist_elsewhere(art, dest, fmt):
    from mas.lab.benchmark.pipeline.persist import persist_artifact

    return persist_artifact(art, dest.with_name("other-" + dest.name), fmt)


def persist_nothing(art, dest, fmt):
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest


def persist_outside(art, dest, fmt):
    from mas.lab.benchmark.pipeline.persist import persist_artifact

    out = dest.parents[1] / "escaped" / dest.name if len(dest.parents) > 2 else dest
    persist_artifact(art, out, fmt)
    return dest


def persist_wrong_format(art, dest, fmt):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("a,b\n1,2\n", encoding="utf-8")
    return dest


def persist_first_only(art, dest, fmt):
    import json

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(json.dumps(r) + "\n" for r in art.records()[:1]), encoding="utf-8")
    return dest


def verdict(case: dict[str, Any], inv_id: str) -> str:
    Shared.info = good()
    Drifting.n = 0
    kw = {"uri": strict_uri, "schema_dir": lambda: SCHEMA_DIR, **{k: v for k, v in case.items() if k != "make"}}
    (row,) = run_invariants(subject(case.get("make", good), **kw), [inv_id])
    return row[2]


MUTANTS = [
    ("NoDescription", {"make": changed(description="")}, "AR-01"),
    ("NoAddressName", {"make": changed(address="/api/artefacts")}, "AR-01"),
    ("EscapingPath", {"make": changed(path="{run_dir}/../x/good.jsonl")}, "AR-02"),
    ("UnknownFolder", {"make": changed(path="{home}/x.jsonl")}, "AR-02"),
    ("UnknownFormat", {"make": changed(format="exe", path="{run_dir}/x.exe")}, "AR-03"),
    ("FormatMismatch", {"make": changed(format="csv")}, "AR-03"),
    ("StreamNotRealtime", {"make": changed(realtime=None)}, "AR-04"),
    ("RealtimeNoStream", {"make": changed(stream=None)}, "AR-04"),
    ("Drifting", {"make": Drifting()}, "AR-05"),
    ("Shared", {"make": Shared()}, "AR-05"),
    ("LaxAddress", {"address": lax_address}, "AR-06"),
    ("LossyUri", {"parse": lossy_parse}, "AR-07"),
    ("LooseParse", {"parse": loose_parse}, "AR-07"),
    ("SameUri", {"uri": same_uri}, "AR-07"),
    ("ShallowList", {"stream": stream_of(copies=False)}, "AR-08"),
    ("Divergent", {"stream": Divergent()}, "AR-08"),
    ("AliasesTheCaller", {"stream": stream_class(AliasesTheCaller)}, "AR-12"),
    ("HandsOutItsRecords", {"stream": stream_class(HandsOutItsRecords)}, "AR-12"),
    ("WritesElsewhere", {"persist": persist_elsewhere}, "AR-13"),
    ("WritesNothing", {"persist": persist_nothing}, "AR-13"),
    ("WritesOutside", {"persist": persist_outside}, "AR-13"),
    ("WrongFormat", {"persist": persist_wrong_format}, "AR-13"),
    ("DropsRecords", {"persist": persist_first_only}, "AR-13"),
    ("OpenAfterSeal", {"stream": stream_of(sealed_ok=True)}, "AR-09"),
    ("LooseUri", {"uri": at.artefact_uri}, "AR-10"),
    ("MissingSchema", {**with_schema("absent.json")}, "AR-11"),
    ("EscapingSchema", {**with_schema("../good.json")}, "AR-11"),
    ("NotJsonSchema", {**with_schema("notjson.json")}, "AR-11"),
    ("InvalidSchema", {**with_schema("invalid.json")}, "AR-11"),
    ("AcceptAllSchema", {**with_schema("acceptall.json")}, "AR-11"),
    ("NoRequiredSchema", {**with_schema("norequired.json")}, "AR-11"),
    ("ListySchema", {**with_schema("listy.json")}, "AR-11"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL: dict[str, set[str]] = {
    "LossyUri": {"AR-10"},
    "SameUri": {"AR-10"},
    "UnknownFormat": set(),
    "NoAddressName": set(),
    "OpenAfterSeal": set(),
    "ShallowList": {"AR-12"},
    "EscapingPath": {"AR-13"},
    "Divergent": {"AR-12"},
}


def test_good_is_correct() -> None:
    assert {i: verdict({}, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("label", "case", "inv_id"), MUTANTS, ids=[f"{m[0]}-{m[2]}" for m in MUTANTS])
def test_mutant_is_caught(label: str, case: dict, inv_id: str) -> None:
    assert verdict(case, inv_id) in ("fail", "error")


@pytest.mark.parametrize(("label", "case", "inv_id"), MUTANTS, ids=[f"{m[0]}-{m[2]}" for m in MUTANTS])
def test_mutant_turns_only_its_invariant_red(label: str, case: dict, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(case, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(label, set()), f"{label} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {m[2] for m in MUTANTS} == set(INVARIANTS)


def test_the_stream_refuses_after_seal_in_the_lab() -> None:
    art = at_stream("trace")
    art.seal()
    with pytest.raises(ArtifactError):
        art.append({"x": 1})


class TestGoodConformance(ArtifactConformance):
    type_name = "trace"

    def _subject(self) -> ArtifactSubject:
        return ArtifactSubject(self.make_info, "trace", uri=strict_uri, stream=at_stream)


# A finding: artefact_uri builds the identity by joining its parts with / and #, and refuses none of them.
FINDINGS: dict[tuple[str, str], str] = {
    (p, i): reason for (k, p, i), reason in known_findings().items() if k == "artifact"
}


def _params():
    for name in sorted(list_artifact_types()):
        for inv_id in INVARIANTS:
            reason = FINDINGS.get((name, inv_id))
            mark = [pytest.mark.xfail(strict=True, reason=reason)] if reason else []
            yield pytest.param(name, inv_id, marks=mark, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_params()))
def test_registered_type_holds(name: str, inv_id: str) -> None:
    (row,) = run_invariants(subject_for(object, name, {}), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
