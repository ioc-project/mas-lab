#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kit's reference plugins declare the optional features of their kind, so that every invariant runs on a plugin
(``certify-all`` fails on one that no plugin runs). Each is certified like any other plugin and must hold."""

from __future__ import annotations

import pytest
from mas.testkit import catalog, certify

REFERENCES = [(kind, ref) for kind, entry in catalog.load()["kinds"].items() for ref in entry.get("references") or []]


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")


def _issue(kind: str, ref: str, tmp_path) -> dict:
    """A certificate made in a process of its own: a process that has run an OS-confined body can no longer reach its
    own loopback for a while on some machines, which would fail the network check of the next sandbox certified."""
    import json
    import os
    import subprocess
    import sys

    code = "import json, sys; from mas.testkit import certify as c; print(json.dumps(c.issue(*sys.argv[1:3])))"
    env = {**os.environ, "MAS_CERTIFICATES_DIR": str(tmp_path / "store")}
    done = subprocess.run([sys.executable, "-c", code, kind, ref], capture_output=True, text=True, env=env, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_references_come_after_the_registered_plugins_of_their_kind() -> None:
    assert REFERENCES
    for kind, ref in REFERENCES:
        names = certify.registered(kind)
        assert names[-1 - [r for k, r in REFERENCES if k == kind][::-1].index(ref)] == ref
        assert all(":" not in n for n in names if n not in [r for k, r in REFERENCES if k == kind])


@pytest.mark.parametrize(("kind", "ref"), REFERENCES, ids=[r for _, r in REFERENCES])
def test_a_reference_plugin_holds_every_invariant_of_its_contract(kind: str, ref: str, tmp_path) -> None:
    cert = _issue(kind, ref, tmp_path) if kind == "execute_sandbox" else certify.issue(kind, ref)
    assert cert["holds"], [(i["id"], i["verdict"], i["detail"]) for i in cert["invariants"] if i["verdict"] != "ok"]
    assert all(i["verdict"] == "ok" for i in cert["invariants"])


def test_a_retrier_and_an_executor_class_is_read_for_what_it_declares() -> None:
    """The kit builds the plugin through a function; what the class declares (settings, a timeout) is still read."""
    from mas.testkit.contracts.executor import ExecutorSubject
    from mas.testkit.contracts.executor import declared as executor_declared
    from mas.testkit.contracts.retrier import RetrierSubject
    from mas.testkit.contracts.retrier import declared as retrier_declared
    from mas.testkit.reference.executor import Executor
    from mas.testkit.reference.retrier import Retrier

    def make(cls):
        def build(**kw):
            return cls(**kw)

        build.__wrapped__ = cls
        return build

    assert retrier_declared(RetrierSubject(make(Retrier), "r")) == {"max_attempts", "numeric_params"}
    assert executor_declared(ExecutorSubject(make(Executor), "e")) == {"timeout"}


def test_the_portable_jail_holds_every_invariant_whichever_sandbox_the_machine_has(tmp_path) -> None:
    """``Sandbox`` is the OS-backed ``confined`` sandbox where the machine has one; the jail is checked on its own, so
    the fallback is covered on a machine that has the backend too."""
    cert = _issue("execute_sandbox", "mas.testkit.reference.sandbox:Jail", tmp_path)
    assert cert["holds"], [(i["id"], i["verdict"], i["detail"]) for i in cert["invariants"] if i["verdict"] != "ok"]
    assert len(cert["invariants"]) == 14


def test_the_reference_sandbox_names_the_one_that_ran() -> None:
    from mas.testkit.reference import sandbox

    note = certify.reference_note("mas.testkit.reference.sandbox:Sandbox")
    assert note == sandbox.which()
    assert note.startswith(("OS-backed confined sandbox (", "portable in-process jail"))
    assert certify.reference_note("mas.testkit.reference.sandbox:Jail").startswith("portable in-process jail")
    assert certify.reference_note("mas.testkit.reference.retrier:Retrier") == ""
    assert certify.reference_note("some.plugin:Plugin") == ""


def test_a_report_prints_which_reference_ran() -> None:
    from mas.testkit import validate

    report = {"certified": [], "notes": [{"kind": "execute_sandbox", "plugin": "x:Sandbox", "note": "portable jail"}]}
    assert "NOTE execute_sandbox x:Sandbox: portable jail" in validate._print_all(report)
