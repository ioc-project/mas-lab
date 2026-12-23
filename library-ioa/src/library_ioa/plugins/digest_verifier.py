#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""artifact_verifier plugin named digest."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.catalog.digest import bundle_digest, parse_digest
from mas.runtime.catalog.errors import DigestMismatch
from mas.runtime.catalog.types import Resolved


class DigestVerifier:
    name = "digest"

    def verify(self, resolved: Resolved, root: Path) -> None:
        computed = bundle_digest(root)
        if not resolved.digest:
            return
        expected = parse_digest(resolved.digest)
        if computed != expected:
            raise DigestMismatch(f"{resolved.kind} {resolved.name!r} digest {computed} does not match {expected}")
