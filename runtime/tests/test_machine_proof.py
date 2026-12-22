#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A certificate beside a table: read and checked, never trusted blindly; ``engine.require_proofs`` acts on it."""

from __future__ import annotations

import base64
import json

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import proof, spec, trace
from mas.runtime.spec.runtime_engine import apply_runtime_engine_to_kernel

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

TABLE = spec.load("dp_scheduler")


@pytest.fixture
def key() -> tuple[Ed25519PrivateKey, dict[str, str]]:
    private = Ed25519PrivateKey.generate()
    public = base64.b64encode(private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    return private, {"k1": public}


def certificate(key, **changes) -> dict:
    cert = {
        "machine": TABLE.name,
        "sha256": TABLE.sha256,
        "verdict": "proven",
        "scope": ["a_turn_can_end"],
        "checker": {"name": "offline-checker", "version": "1"},
        "issued": "2026-12-20",
        **changes,
    }
    sig = key[0].sign(proof.certificate_id(cert).encode("ascii"))
    cert["signature"] = {"alg": "ed25519", "key_id": "k1", "sig": base64.b64encode(sig).decode()}
    return cert


def write(tmp_path, cert) -> str:
    path = tmp_path / "dp_scheduler.proof.json"
    path.write_text(json.dumps(cert), encoding="utf-8")
    return str(path)


def test_a_signed_certificate_for_this_table_makes_it_proven(tmp_path, key) -> None:
    state = proof.check(TABLE, write(tmp_path, certificate(key)), key[1])
    assert state.state == "proven"
    assert "offline-checker" in str(state)


def test_a_bounded_certificate_says_its_bounds(tmp_path, key) -> None:
    state = proof.check(TABLE, write(tmp_path, certificate(key, verdict="bounded", bounds={"depth": 4})), key[1])
    assert state.state == "bounded"
    assert "'depth': 4" in str(state)


def test_no_certificate_is_unproven(tmp_path) -> None:
    assert proof.check(TABLE, None).state == "unproven"
    assert proof.check(TABLE, tmp_path / "missing.json").state == "unproven"


def test_a_certificate_for_another_digest_is_changed_and_names_both(tmp_path, key) -> None:
    state = proof.check(TABLE, write(tmp_path, certificate(key, sha256="a" * 64)), key[1])
    assert state.state == "changed"
    assert "a" * 64 in state.detail
    assert TABLE.sha256 in state.detail


@pytest.mark.parametrize("what", ["tampered", "unknown_key", "unsigned", "refuted", "unreadable", "bad_algorithm"])
def test_a_certificate_that_cannot_be_trusted_is_invalid(tmp_path, key, what) -> None:
    cert = certificate(key)
    if what == "tampered":
        cert["scope"] = ["something else"]
    elif what == "unknown_key":
        cert["signature"]["key_id"] = "other"
    elif what == "unsigned":
        del cert["signature"]
    elif what == "refuted":
        cert = certificate(key, verdict="refuted")
    elif what == "bad_algorithm":
        cert["signature"]["alg"] = "rsa"
    path = write(tmp_path, cert)
    if what == "unreadable":
        (tmp_path / "dp_scheduler.proof.json").write_text("{not json", encoding="utf-8")
    assert proof.check(TABLE, path, key[1]).state == "invalid"


def test_a_certificate_that_is_not_an_object_is_invalid(tmp_path, key) -> None:
    (tmp_path / "dp_scheduler.proof.json").write_text("[1]", encoding="utf-8")
    assert proof.check(TABLE, tmp_path / "dp_scheduler.proof.json", key[1]).state == "invalid"


def test_trusted_keys_are_read_from_a_file(tmp_path, key) -> None:
    file = tmp_path / "trusted-keys.yaml"
    file.write_text(
        f"keys:\n  - {{key_id: k1, alg: ed25519, public: {key[1]['k1']}}}\n  - {{key_id: k2, alg: rsa, public: x}}\n"
    )
    assert proof.trusted_keys(file) == key[1]
    assert proof.trusted_keys(tmp_path / "none.yaml") == {}
    assert proof.trusted_keys(None) == {}


def test_require_proofs_lists_what_is_not_proven() -> None:
    unproven = {"dp_scheduler": proof.Proof("unproven", "no certificate")}
    assert proof.enforce(unproven, "off") == []
    assert proof.enforce(unproven, "warn") == ["dp_scheduler: unproven: no certificate"]
    assert proof.enforce({"a": proof.Proof("bounded"), "b": proof.Proof("proven")}, "refuse") == []
    with pytest.raises(ValueError, match="one of off, warn, refuse"):
        proof.enforce(unproven, "sometimes")


def test_the_states_of_the_tables_in_a_directory(tmp_path, key) -> None:
    write(tmp_path, certificate(key))
    states = proof.states_of([TABLE, spec.load("activation")], tmp_path, key[1])
    assert {n: p.state for n, p in states.items()} == {"dp_scheduler": "proven", "activation": "unproven"}


def test_a_kernel_reports_the_proof_state_and_refuse_stops_one_with_an_unproven_table() -> None:
    seen: list[dict] = []
    old = trace.set_trace(True, sink=seen.append)
    try:
        RuntimeKernel(config=KernelConfig(machine_events=True))
        assert [m["proof"] for e in seen if e["event"] == "machines_loaded" for m in e["machines"]] == ["unproven"]
        RuntimeKernel(config=KernelConfig(require_proofs="warn"))
        with pytest.raises(ValueError, match="not proven"):
            RuntimeKernel(config=KernelConfig(require_proofs="refuse"))
    finally:
        trace.set_trace(old)


def test_the_setting_comes_from_the_runtime_engine_spec() -> None:
    cfg = apply_runtime_engine_to_kernel(KernelConfig(), {"require_proofs": "warn"})
    assert cfg.require_proofs == "warn"
    assert KernelConfig().require_proofs == "off"
