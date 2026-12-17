#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``identity-service-app``: a ``secret_generator`` that makes an agent an app of the AGNTCY Identity Service.

The value of the secret is the app's own API key. Naming the generator in ``secrets.generate`` (or using it behind a
``per_agent_secret``) creates, for each missing secret, one app named like the secret (without ``prefix``), with the
org API key (a secret reference, revealed here and never kept), and stores the key the service returns. The calls go
through the Identity Service SDK, in a child process of an interpreter that has it (the SDK pins ``mcp<2``). An app
that exists while its secret does not is not ours: the generator fails instead of reusing the name.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

from mas.runtime.secrets import SecretRef, child_env, current_resolver
from mas.runtime.secrets.ref import parse_secret_ref

_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class IdentityServiceClient:
    """The two calls of the Identity Service SDK this generator needs. The org key goes in on stdin."""

    def __init__(self, api_key: str, python: str = "") -> None:
        self._key = api_key
        self._python = python or sys.executable

    def _run(self, op: str, **args: Any) -> Any:
        worker = Path(__file__).with_name("_sdk_worker.py")
        done = subprocess.run(
            [self._python, "-I", str(worker), op],
            input=json.dumps({"api_key": self._key, "args": args}),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=child_env(),
        )
        if done.returncode != 0:
            raise RuntimeError(f"the Identity Service call {op!r} failed")
        return json.loads(done.stdout)

    def app_names(self) -> set[str]:
        return set(self._run("app_names"))

    def create_app(self, name: str, description: str) -> str:
        """Create an A2A agent app; return its own API key."""
        return str(self._run("create_app", name=name, description=description))


class IdentityServiceAppGenerator:
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "required": ["org_key"],
        "additionalProperties": False,
        "properties": {
            "org_key": {"type": "object", "description": "SecretRef of the org API key: {secret: NAME}."},
            "prefix": {"type": "string", "description": "Removed from the secret name to give the app name."},
            "python": {"type": "string", "description": "An interpreter that has agntcy-identity-service-sdk."},
        },
    }
    # Tests replace this.
    client_factory: ClassVar[Any] = IdentityServiceClient

    def generate(self, ref: SecretRef, params: Mapping[str, Any]) -> bytes:
        name = ref.name.removeprefix(str(params.get("prefix") or ""))
        if not _NAME.match(name):
            raise ValueError(f"{ref.name!r} does not give a valid Identity Service app name")
        org_ref = parse_secret_ref(params["org_key"], field="org_key")
        org = self.client_factory(current_resolver().reveal(org_ref).strip(), str(params.get("python") or ""))
        if name in org.app_names():
            raise RuntimeError(f"app {name!r} exists in the Identity Service and its key is not kept here")
        return str(org.create_app(name, name)).encode()
