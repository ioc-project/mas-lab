#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""SecretGenerator protocol. Implementations are plugins; the runtime has none and never calls one."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Protocol, runtime_checkable

from mas.runtime.secrets.ref import SecretRef


@runtime_checkable
class SecretGenerator(Protocol):
    """Make the value of a secret. Only ``mas-ctl`` calls it, when it writes the file store.

    It is pure: it returns the value and never reads or writes a store. The value is never logged, put in an
    error or kept. ``PARAMS_SCHEMA`` is the JSON Schema (draft 7) of its ``params``; ``mas-ctl`` checks the params
    against it once, so ``generate`` reads them without checking.
    """

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]

    def generate(self, ref: SecretRef, params: Mapping[str, Any]) -> bytes:
        """A fresh value for *ref*, from the ``params`` of its ``secrets.generate`` entry (valid under the schema)."""
