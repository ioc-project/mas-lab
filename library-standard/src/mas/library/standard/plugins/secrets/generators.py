#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Secret generators: ``ed25519-seed`` and ``random-bytes``. Pure: a value out, no store, nothing logged."""

from __future__ import annotations

import base64
import os
from collections.abc import Mapping
from typing import Any, ClassVar

from mas.library.standard.plugins.secrets.file_store import DEFAULT_MAX_BYTES
from mas.runtime.secrets.ref import SecretRef


class Ed25519SeedGenerator:
    """32 random bytes, base64: the seed an identity scheme's ``key`` reads as an Ed25519 key."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object", "additionalProperties": False, "examples": [{}]}

    def generate(self, ref: SecretRef, params: Mapping[str, Any]) -> bytes:
        return base64.b64encode(os.urandom(32))


class RandomBytesGenerator:
    """``bytes`` random bytes written as ``encoding`` (``base64`` or ``hex``). Both parameters are required."""

    # The cap keeps the encoded text, hex included (twice the size), within the file store's size cap.
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["bytes", "encoding"],
        "examples": [{"bytes": 16, "encoding": "hex"}, {"bytes": 24, "encoding": "base64"}],
        "properties": {
            "bytes": {"type": "integer", "minimum": 1, "maximum": DEFAULT_MAX_BYTES // 2},
            "encoding": {"enum": ["base64", "hex"]},
        },
    }

    def generate(self, ref: SecretRef, params: Mapping[str, Any]) -> bytes:
        raw = os.urandom(params["bytes"])
        return base64.b64encode(raw) if params["encoding"] == "base64" else raw.hex().encode("ascii")
