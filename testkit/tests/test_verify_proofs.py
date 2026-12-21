#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl verify`` reports the proof file of each table: optional, never required unless the spec asks."""

from __future__ import annotations

import base64
import json
import shutil

import pytest
from mas.runtime.machines import proof, spec
from mas.testkit import certify, verify

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

AGENTS = {"a": {"spec": {"design_pattern": "react", "communication": {"receive_api": {"type": "queue"}}}}}
TABLE = spec.load("dp_scheduler")


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")


@pytest.fixture
def specs(tmp_path, monkeypatch):
    """A copy of the built-in tables, so a proof file can sit beside one."""
    copy = tmp_path / "specs"
    shutil.copytree(spec.SPECS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(spec, "SPECS", copy)
    return copy


@pytest.fixture
def key():
    private = Ed25519PrivateKey.generate()
    return private, {"k1": base64.b64encode(private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()}


def sign(key, specs, **changes) -> None:
    cert = {"machine": "dp_scheduler", "sha256": TABLE.sha256, "verdict": "proven", "checker": {"name": "c"}, **changes}
    sig = key[0].sign(proof.certificate_id(cert).encode("ascii"))
    cert["signature"] = {"alg": "ed25519", "key_id": "k1", "sig": base64.b64encode(sig).decode()}
    (specs / "dp_scheduler.proof.json").write_text(json.dumps(cert), encoding="utf-8")


def passes(report) -> bool:
    """Whether the proofs alone fail the run (the plugins of this small spec are not all loadable, so ``ok`` as a
    whole is not the question)."""
    return not any(
        verify.proof_failures(a["machines"]["proofs"], report["require_proofs"]) for a in report["agents"].values()
    )


def states(report) -> dict[str, str]:
    return {n: p["state"] for n, p in report["agents"]["a"]["machines"]["proofs"].items()}


def test_with_no_proof_file_every_table_is_unproven_and_nothing_fails(specs) -> None:
    report = verify.verify(AGENTS, proof_keys={})
    assert report["ok"] == verify.verify(AGENTS, proof_keys={}, require_proofs="warn")["ok"]
    assert set(states(report).values()) == {"unproven"} and "dp_scheduler" in states(report)
    assert passes(report)
    assert "proof " not in verify.render(report)  # silent by default


def test_a_valid_proof_file_is_proven_and_listed_with_verbose(specs, key) -> None:
    sign(key, specs)
    report = verify.verify(AGENTS, proof_keys=key[1])
    assert states(report)["dp_scheduler"] == "proven"
    assert passes(report)
    assert "proof dp_scheduler: proven" in verify.render(report, verbose=True)


def test_a_bounded_proof_prints_its_bounds(specs, key) -> None:
    sign(key, specs, verdict="bounded", bounds={"depth": 4})
    report = verify.verify(AGENTS, proof_keys=key[1])
    assert states(report)["dp_scheduler"] == "bounded"
    assert "within {'depth': 4}" in verify.render(report, verbose=True)


def test_a_proof_for_another_table_is_changed_and_fails(specs, key) -> None:
    sign(key, specs, sha256="0" * 64)
    report = verify.verify(AGENTS, proof_keys=key[1])
    assert states(report)["dp_scheduler"] == "changed" and not passes(report)
    assert "proof dp_scheduler: changed PROBLEM" in verify.render(report)


def test_an_untrusted_or_refuted_proof_is_invalid_and_fails(specs, key) -> None:
    sign(key, specs)
    assert states(verify.verify(AGENTS, proof_keys={}))["dp_scheduler"] == "invalid"
    sign(key, specs, verdict="refuted")
    report = verify.verify(AGENTS, proof_keys=key[1])
    assert states(report)["dp_scheduler"] == "invalid" and not passes(report)
    (specs / "dp_scheduler.proof.json").write_text("{", encoding="utf-8")
    assert states(verify.verify(AGENTS, proof_keys=key[1]))["dp_scheduler"] == "invalid"


def test_require_proofs_warns_or_refuses_on_a_table_nobody_checked(specs) -> None:
    warn = verify.verify(AGENTS, require_proofs="warn", proof_keys={})
    assert passes(warn) and "proof dp_scheduler: unproven" in verify.render(warn)
    refuse = verify.verify(AGENTS, require_proofs="refuse", proof_keys={})
    assert not passes(refuse) and refuse["ok"] is False


def test_an_unknown_require_proofs_is_refused() -> None:
    with pytest.raises(ValueError, match="off, warn, refuse"):
        verify.verify(AGENTS, require_proofs="sometimes")


def test_the_trusted_keys_default_to_the_config_directory(specs, key, tmp_path, monkeypatch) -> None:
    sign(key, specs)
    config = tmp_path / "config"
    config.mkdir()
    (config / "trusted-keys.yaml").write_text(f"keys:\n  - key_id: k1\n    alg: ed25519\n    public: {key[1]['k1']}\n")
    monkeypatch.setattr("mas.runtime.xdg.mas_config_dir", lambda: config)
    assert states(verify.verify(AGENTS))["dp_scheduler"] == "proven"
