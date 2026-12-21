#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The sandbox policy kit is mutation-tested: each broken format turns its named invariant red; the three registered
formats (native, srt, oci) hold every one."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.sandbox.policy import NativePolicy, OciPolicy, SrtPolicy
from mas.runtime.contracts.sandbox import SandboxPolicy
from mas.runtime.registry import get_registry
from mas.testkit.contracts.sandbox_policy import (
    INVARIANTS,
    SAMPLES,
    SandboxPolicyConformance,
    SandboxPolicySubject,
    run_invariants,
)


class Good(NativePolicy):
    """The native format, under the name it is registered with."""


class DropsWhatItCannotDo(SrtPolicy):
    """The srt format that forgets to report a domain allow-list."""

    def load(self, path):
        policy = super().load(path)
        return SandboxPolicy(**{**policy.__dict__, "unsupported": ()})


class RefusesNothing(Good):
    """An unknown key is dropped, not reported."""

    def load(self, path):
        import yaml

        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(doc, dict):
            raise ValueError(f"{path}: not a mapping")
        keep = {k: v for k, v in doc.items() if k in self._KEYS}
        tmp = path.with_name(path.name + ".kept")
        try:
            import json

            tmp.write_text(json.dumps(keep), encoding="utf-8")
            return super().load(tmp)
        finally:
            tmp.unlink(missing_ok=True)


class EmptyWhenMissing(Good):
    def load(self, path):
        if not path.exists():
            return SandboxPolicy()
        return super().load(path)


class AcceptsAList(Good):
    def load(self, path):
        import yaml

        if isinstance(yaml.safe_load(path.read_text(encoding="utf-8")), list):
            return SandboxPolicy()
        return super().load(path)


class CoercesTypes(Good):
    def load(self, path):
        import yaml

        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(doc, dict) and isinstance(doc.get("timeout_s"), str):
            return SandboxPolicy()  # reads "soon" as no limit
        return super().load(path)


class ErrorsWithoutTheFile(Good):
    def load(self, path):
        try:
            return super().load(path)
        except ValueError:
            raise ValueError("not a policy file") from None


class LeavesAFile(Good):
    def load(self, path):
        policy = super().load(path)
        path.with_name("policy.cache").write_text("x", encoding="utf-8")
        return policy


class Drifts(Good):
    calls = 0

    def load(self, path):
        type(self).calls += 1
        policy = super().load(path)
        if type(self).calls % 2 == 0:
            return SandboxPolicy(**{**policy.__dict__, "timeout_s": 99.0})
        return policy


class EmptyMeansOpen(Good):
    """An empty file reads as a stricter-looking default than it is: it asks for a network cut nobody wrote."""

    def load(self, path):
        policy = super().load(path)
        if not policy.options():
            return SandboxPolicy(deny_network=True)
        return policy


class WrongName(Good):
    name = "something_else"


def verdict(cls: type, inv_id: str) -> str:
    subject = SandboxPolicySubject(cls, "srt" if issubclass(cls, SrtPolicy) else "native")
    (row,) = run_invariants(subject, [inv_id])
    return row[2]


MUTANTS = [
    (DropsWhatItCannotDo, "SB-03"),
    (RefusesNothing, "SB-03"),
    (EmptyWhenMissing, "SB-04"),
    (ErrorsWithoutTheFile, "SB-05"),
    (AcceptsAList, "SB-05"),
    (CoercesTypes, "SB-06"),
    (LeavesAFile, "SB-02"),
    (Drifts, "SB-02"),
    (EmptyMeansOpen, "SB-07"),
    (WrongName, "SB-08"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    Drifts.calls = 0
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} | {"SB-01"} == set(INVARIANTS)


def test_a_format_that_reads_the_wrong_options_fails_sp_01() -> None:
    class Wrong(Good):
        def load(self, path):
            policy = super().load(path)
            return SandboxPolicy(**{**policy.__dict__, "deny_network": not policy.deny_network})

    assert verdict(Wrong, "SB-01") in ("fail", "error")


def test_a_format_the_kit_has_no_sample_for_fails_never_skips() -> None:
    (row,) = run_invariants(SandboxPolicySubject(Good, "unknown_format"), ["SB-01"])
    assert row[2] in ("fail", "error")  # a check that cannot run is a failure, not a skip


class TestGoodConformance(SandboxPolicyConformance):
    plugin_class = Good
    plugin_name = "native"


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_the_registered_format_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("sandbox_policy", name).load_class()
    assert cls in (NativePolicy, SrtPolicy, OciPolicy)
    rows = run_invariants(SandboxPolicySubject(cls, name))
    assert [(r[0], r[2], r[3]) for r in rows if r[2] != "ok"] == []
