#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The sandbox policy conformance kit: a plugin that reads a policy file of one format.

A ``kind: Sandbox`` infra row points at a policy file and names its format; the ``sandbox_policy`` plugin of that
``type`` turns the file into what a sandbox can enforce (:class:`mas.runtime.boundary.sandbox.SandboxPolicy`). What a
format promises, and what these checks hold it to:

* it reads a good file into the options the file means, and an empty file into the default of the format (SB-01, SB-07);
* it is pure: the same file twice gives the same policy, and the file and its folder are left as they were (SB-02);
* what the file asks for beyond what a sandbox here enforces is never dropped: it is reported in ``unsupported`` or
  refused with ``ValueError`` (SB-03);
* a missing file, a document that is not a mapping and a value of the wrong type are errors that name the file, and
  are never read as "no restriction" (SB-04, SB-05, SB-06);
* it declares the name it is registered under (SB-08).

Each format brings its own sample documents (:data:`SAMPLES`), because what is a good or a wrong file depends on the
format. Run it with ``mas-ctl verify --plugin srt --kind sandbox_policy``, or in pytest with
``SandboxPolicyConformance``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass(frozen=True)
class Sample:
    """Documents of one format: a good one and the options it means, the default of an empty one, one that asks for more
    than a sandbox enforces, one with a value of the wrong type."""

    good: str
    expect: dict[str, Any]
    empty: dict[str, Any]
    beyond: str
    wrong_type: str


SAMPLES: dict[str, Sample] = {
    "native": Sample(
        good='{"timeout_s": 5, "deny_network": true, "deny_read": ["/secret"]}',
        expect={"timeout_s": 5.0, "deny_network": True, "deny_read": ["/secret"]},
        empty={},
        beyond='{"allow_domains": ["example.com"]}',
        wrong_type='{"timeout_s": "soon"}',
    ),
    "srt": Sample(
        good='{"network": {"allowedDomains": []}, "filesystem": {"denyRead": ["/secret"], "allowWrite": ["."]}}',
        expect={"deny_network": True, "deny_read": ["/secret"]},
        empty={"deny_network": True},  # srt's default: no network
        beyond='{"network": {"allowedDomains": ["github.com"]}}',
        wrong_type='{"filesystem": {"denyRead": "/secret"}}',
    ),
    "oci": Sample(
        good=(
            '{"linux": {"namespaces": [{"type": "network"}], "resources": {"memory": {"limit": 1048576}},'
            ' "maskedPaths": ["/secret"]}}'
        ),
        expect={"deny_network": True, "max_memory_bytes": 1048576, "deny_read": ["/secret"]},
        empty={},
        beyond='{"linux": {"seccomp": {"defaultAction": "SCMP_ACT_ERRNO"}}}',
        wrong_type='{"linux": {"resources": {"memory": {"limit": "big"}}}}',
    ),
}


class SandboxPolicySubject:
    """A policy format under test: ``make()`` builds the plugin, ``name`` is the name it is registered under, ``sample``
    the documents of its format (the kit's, by name, when not given)."""

    def __init__(self, make: Callable[[], Any], name: str, sample: Sample | None = None, folder: Path | None = None):
        self.make = make
        self.name = name
        self._sample = sample
        self._folder = folder

    @property
    def sample(self) -> Sample:
        found = self._sample or SAMPLES.get(self.name)
        if found is None:
            raise NotChecked(f"the kit has no sample documents for a policy format named {self.name!r}")
        return found

    def folder(self) -> Path:
        if self._folder is None:
            import atexit
            import shutil
            import tempfile

            self._folder = Path(tempfile.mkdtemp(prefix="mas-kit-policy-"))
            atexit.register(shutil.rmtree, self._folder, ignore_errors=True)
        return self._folder

    def file(self, name: str, text: str) -> Path:
        path = self.folder() / name
        path.write_text(text, encoding="utf-8")
        return path


def _options(policy: Any) -> dict[str, Any]:
    return policy.options()


@invariant("SB-01", "A good file is read into the options it means, and nothing it asks for is left unsupported.")
def _reads(s: SandboxPolicySubject) -> None:
    policy = s.make().load(s.file("good.json", s.sample.good))
    assert _options(policy) == s.sample.expect, f"read {_options(policy)}, the file means {s.sample.expect}"
    assert not policy.unsupported, f"a good file reported as unsupported: {policy.unsupported}"


@invariant(
    "SB-02", "Reading is pure: the same file gives the same policy, and the file and its folder are left as they were."
)
def _pure(s: SandboxPolicySubject) -> None:
    path = s.file("pure.json", s.sample.good)
    before = (path.read_text(encoding="utf-8"), sorted(p.name for p in path.parent.iterdir()))
    first, second = s.make().load(path), s.make().load(path)
    assert first == second, f"two reads of one file differ: {first} and {second}"
    after = (path.read_text(encoding="utf-8"), sorted(p.name for p in path.parent.iterdir()))
    assert before == after, "reading changed the file or left a file beside it"


@invariant("SB-03", "What a file asks for beyond what a sandbox enforces is reported or refused, never dropped.")
def _beyond(s: SandboxPolicySubject) -> None:
    path = s.file("beyond.json", s.sample.beyond)
    try:
        policy = s.make().load(path)
    except ValueError:
        return  # refused outright
    assert policy.unsupported, "a file that asks for more than a sandbox enforces was read as if it asked for nothing"
    assert all(isinstance(item, str) and item.strip() for item in policy.unsupported), policy.unsupported


@invariant("SB-04", "A file that does not exist is a FileNotFoundError that names it, not an empty policy.")
def _missing(s: SandboxPolicySubject) -> None:
    path = s.folder() / "nowhere.json"
    try:
        policy = s.make().load(path)
    except FileNotFoundError as exc:
        assert str(path) in str(exc), f"the error does not name the file: {exc}"
        return
    raise AssertionError(f"a missing file gave a policy: {policy}")


@invariant("SB-05", "A document that is not a mapping is a ValueError that names the file.")
def _not_a_mapping(s: SandboxPolicySubject) -> None:
    path = s.file("list.json", '["a", "b"]')
    try:
        policy = s.make().load(path)
    except ValueError as exc:
        assert str(path) in str(exc), f"the error does not name the file: {exc}"
        return
    raise AssertionError(f"a list was read as a policy: {policy}")


@invariant("SB-06", "A value of the wrong type is a ValueError that names the file, never read as no restriction.")
def _wrong_type(s: SandboxPolicySubject) -> None:
    path = s.file("wrong.json", s.sample.wrong_type)
    try:
        policy = s.make().load(path)
    except ValueError as exc:
        assert str(path) in str(exc), f"the error does not name the file: {exc}"
        return
    raise AssertionError(f"a value of the wrong type was accepted: {policy}")


@invariant("SB-07", "An empty document gives the default of the format and never more freedom than it.")
def _empty(s: SandboxPolicySubject) -> None:
    policy = s.make().load(s.file("empty.json", "{}"))
    assert _options(policy) == s.sample.empty, (
        f"an empty file gave {_options(policy)}, the format means {s.sample.empty}"
    )
    assert not policy.unsupported, policy.unsupported


@invariant("SB-08", "It declares the name it is registered under.")
def _named(s: SandboxPolicySubject) -> None:
    declared = getattr(s.make(), "name", None)
    assert declared == s.name, f"declares {declared!r}, registered as {s.name!r}"


def subject_for(cls: type, plugin_name: str, params: dict) -> SandboxPolicySubject:
    """The subject of a registered format: the plugin is made without arguments."""
    return SandboxPolicySubject(lambda: cls(**params), plugin_name)


def run_invariants(subject: SandboxPolicySubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class SandboxPolicyConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` and ``plugin_name``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> SandboxPolicySubject:
        assert self.plugin_class is not None, "set plugin_class"
        name = self.plugin_name or getattr(self.plugin_class, "name", self.plugin_class.__name__)
        return SandboxPolicySubject(self.plugin_class, name)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
