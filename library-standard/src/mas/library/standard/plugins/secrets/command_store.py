#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Command secret store: the value is the standard output of a command the workspace names.

``argv`` is a list; ``{name}`` and ``{key}`` in each part are the ref's name and key (they match
``[a-z0-9._-]``, so a part can not become two arguments). No shell. The value is never in the argv.
The child gets the host's child environment (``child_env``), not the whole one.
Use it to read from a secret manager that has a command line (``shadictl get-secret --key
agents/{name}/{key}``, ``op read``, ``pass show``, ``vault kv get -field=value``).
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from typing import Hashable

from mas.runtime.secrets import child_env
from mas.runtime.secrets.errors import SecretDenied, SecretMissing
from mas.runtime.secrets.ref import NAME_PATTERN, SecretRef
from mas.runtime.secrets.store import SecretInfo
from mas.runtime.secrets.value import SecretValue, clean_secret_bytes

DEFAULT_MAX_BYTES = 65_536
_NAME_RE = re.compile(NAME_PATTERN)


class CommandSecretStore:
    """Run ``argv`` for a ref; exit 0 and some output is the value, anything else is a missing secret."""

    def __init__(self, argv: Sequence[str], *, timeout_s: float = 10.0, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        if not argv or not all(isinstance(part, str) and part for part in argv):
            raise ValueError("secrets.argv must be a non-empty list of non-empty strings")
        if not any("{name}" in part for part in argv):
            raise ValueError("secrets.argv must hold {name}, or every ref would read the same secret")
        self.argv = tuple(argv)
        self.timeout_s = float(timeout_s)
        self.max_bytes = int(max_bytes)

    def get(self, ref: SecretRef) -> SecretValue:
        for token in (ref.name, ref.key):
            # A ref built past SecretRef's own check must not become a path or a second argument.
            if not isinstance(token, str) or not _NAME_RE.match(token):
                raise SecretDenied(ref, "is not a valid secret name")
        argv = [part.replace("{name}", ref.name).replace("{key}", ref.key) for part in self.argv]
        try:
            done = subprocess.run(  # noqa: S603
                argv, capture_output=True, timeout=self.timeout_s, check=False, env=child_env()
            )
        except FileNotFoundError:
            raise SecretDenied(ref, f"command {self.argv[0]!r} not found") from None
        except subprocess.TimeoutExpired:
            raise SecretDenied(ref, "command timed out") from None
        except OSError:
            raise SecretDenied(ref, "command could not run") from None
        out = done.stdout
        if done.returncode != 0 or not out.strip():
            raise SecretMissing(ref)  # the command's stderr may say too much; it is not kept
        if len(out) > self.max_bytes:
            raise SecretDenied(ref, "value is larger than the size cap")
        return SecretValue(clean_secret_bytes(ref, out), name=ref.name)

    def describe(self, ref: SecretRef) -> SecretInfo:
        try:
            return SecretInfo(present=True, size=len(self.get(ref)))
        except (SecretMissing, SecretDenied) as exc:
            return SecretInfo(present=False, size=0, reason=exc.reason)

    def change_token(self, ref: SecretRef) -> Hashable:
        """Never a hash of the value. A new object each call so the resolver re-reads."""
        return object()
