#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the run may say about a table: has someone checked it, and is the file the one that was checked?

Optional and off by default. A certificate is a file ``<machine>.proof.json`` beside the table::

    {"machine": "dp_scheduler", "sha256": "<canonical digest of the table>", "verdict": "proven|bounded|refuted",
     "scope": ["a_turn_can_end", ...], "bounds": {"depth": 4}, "checker": {"name": "...", "version": "..."},
     "issued": "2026-12-20", "signature": {"alg": "ed25519", "key_id": "...", "sig": "<base64>"}}

It is made outside this repository; here it is only read and checked. The state of a table is one of

- ``proven``: a certificate whose digest is the table's, whose verdict is proven, signed by a key in
  ``config/trusted-keys.yaml``;
- ``bounded``: the same, proven within the stated ``bounds`` (they are part of the state);
- ``unproven``: no certificate;
- ``changed``: a certificate for another digest: the table is not the one that was checked (both digests are said);
- ``invalid``: a certificate that cannot be trusted (bad signature, unknown key, refuted, unreadable, unsigned).

The state never upgrades silently: a missing key library or an unreadable file is ``invalid``, not ``unproven``.
The signature is over the certificate id: the sha256 of the certificate without its ``signature``, as sorted JSON.
Checking an ed25519 signature needs the ``cryptography`` package; without it a signed certificate is ``invalid``.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mas.runtime.machines.spec import Machine

STATES = ("proven", "bounded", "unproven", "changed", "invalid")
REQUIRE = ("off", "warn", "refuse")


@dataclass(frozen=True)
class Proof:
    state: str
    detail: str = ""
    bounds: Mapping[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        bounds = f" within {dict(self.bounds)}" if self.state == "bounded" and self.bounds else ""
        return f"{self.state}{bounds}" + (f": {self.detail}" if self.detail else "")


def certificate_id(certificate: Mapping[str, Any]) -> str:
    """The id a signature covers: the digest of the certificate without its signature."""
    body = {k: v for k, v in certificate.items() if k != "signature"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def trusted_keys(path: str | Path | None) -> dict[str, str]:
    """``key_id -> base64 public key`` from ``config/trusted-keys.yaml`` (``keys: [{key_id, alg, public}]``)."""
    if path is None or not Path(path).is_file():
        return {}
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    data = safe_yaml_load(Path(path).read_text(encoding="utf-8")) or {}
    return {
        str(k["key_id"]): str(k["public"])
        for k in data.get("keys", ())
        if isinstance(k, Mapping) and k.get("alg", "ed25519") == "ed25519"
    }


def _signature_problem(certificate: Mapping[str, Any], keys: Mapping[str, str]) -> str:
    """``""`` when the signature verifies, else why it does not."""
    signature = certificate.get("signature")
    if not isinstance(signature, Mapping):
        return "the certificate is not signed"
    if signature.get("alg") != "ed25519":
        return f"unknown signature algorithm {signature.get('alg')!r}"
    public = keys.get(str(signature.get("key_id")))
    if public is None:
        return f"the key {signature.get('key_id')!r} is not in the trusted keys"
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return "the cryptography package is not installed, so the signature cannot be checked"
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(
            base64.b64decode(str(signature.get("sig"))), certificate_id(certificate).encode("ascii")
        )
    except (InvalidSignature, ValueError, TypeError):
        return "the signature does not verify"
    return ""


def check(machine: Machine, certificate_path: str | Path | None, keys: Mapping[str, str] | None = None) -> Proof:
    """The state of ``machine`` given the file that may certify it."""
    if certificate_path is None or not Path(certificate_path).is_file():
        return Proof("unproven", "no certificate")
    try:
        certificate = json.loads(Path(certificate_path).read_text(encoding="utf-8"))
        if not isinstance(certificate, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as exc:
        return Proof("invalid", f"the certificate cannot be read ({exc})")
    if certificate.get("sha256") != machine.sha256:
        return Proof("changed", f"the certificate is for {certificate.get('sha256')}, the table is {machine.sha256}")
    problem = _signature_problem(certificate, keys or {})
    if problem:
        return Proof("invalid", problem)
    verdict = certificate.get("verdict")
    if verdict == "proven":
        return Proof("proven", f"checked by {(certificate.get('checker') or {}).get('name', 'unnamed')}")
    if verdict == "bounded":
        return Proof("bounded", "", dict(certificate.get("bounds") or {}))
    return Proof("invalid", f"the certificate says {verdict!r}")


def certificate_path(machine: Machine, directory: str | Path) -> Path:
    return Path(directory) / f"{machine.name}.proof.json"


def states_of(
    machines: Iterable[Machine], directory: str | Path | None, keys: Mapping[str, str] | None = None
) -> dict[str, Proof]:
    """The state of each machine whose certificate would sit in ``directory`` (the built-in tables: ``specs``)."""
    return {m.name: check(m, None if directory is None else certificate_path(m, directory), keys) for m in machines}


def enforce(proofs: Mapping[str, Proof], require: str) -> list[str]:
    """What ``require_proofs`` says about these states: the problems (``warn``: to log, ``refuse``: to raise)."""
    if require not in REQUIRE:
        raise ValueError(f"require_proofs is one of {', '.join(REQUIRE)}, not {require!r}")
    if require == "off":
        return []
    return [f"{name}: {proof}" for name, proof in proofs.items() if proof.state not in {"proven", "bounded"}]
