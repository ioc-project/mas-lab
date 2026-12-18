#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``identity-service-badge``: a ``lifecycle_hook`` that issues an AGNTCY Identity Service badge for an exposed agent.

On ``agent.opened`` it reveals the agent's own app key (the secret ``prefix`` + agent id, made earlier by the
``identity-service-app`` generator) and asks the Identity Service for a badge for the agent's card, which holds the
agent's did. It creates no app and keeps no secret. The SDK pins ``mcp<2``, so the call runs in a child process of the
interpreter named by ``python``. The service reads the card from a URL; the hook serves it on a loopback port for the
length of the call.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar

from mas.runtime.aio import new_thread
from mas.runtime.secrets import SecretRef
from mas.runtime.secrets.errors import SecretMissing

DID_EXT = "https://agntcy.org/shadi/ext/did/v1"


class BadgeClient:
    """The one SDK call this hook needs. The key goes in on stdin, never on the command line. Replaced in tests."""

    def __init__(self, api_key: str, python: str = "", env: Mapping[str, str] | None = None) -> None:
        self._key = api_key
        self._python = python or sys.executable
        self._env = dict(env or {})  # the session's host_env: what a child of a hook may inherit

    def issue_badge(self, card_url: str) -> None:
        worker = Path(__file__).with_name("_sdk_worker.py")
        done = subprocess.run(
            [self._python, "-I", str(worker), "issue_badge"],
            input=json.dumps({"api_key": self._key, "args": {"card_url": card_url}}),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=self._env,
        )
        if done.returncode != 0:
            raise RuntimeError("the Identity Service call 'issue_badge' failed")


class IdentityServiceBadgeHook:
    kind: ClassVar[str] = "lifecycle_hook"
    blocking: ClassVar[bool] = True  # `on_error: fail` can stop a start that has no badge
    events: ClassVar[frozenset[str]] = frozenset({"agent.opened"})
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "prefix": {"type": "string", "description": "Put before the agent id to give the name of its app key."},
            "python": {"type": "string", "description": "An interpreter that has agntcy-identity-service-sdk."},
        },
        "examples": [{"python": "true"}],  # `true` stands in for the interpreter: the wiring runs, no SDK is called
    }
    # Tests replace this.
    client_factory: ClassVar[Any] = BadgeClient

    def check(self, run: Any, params: Mapping[str, Any]) -> list[str]:
        return []

    def on(self, event: str, ctx: Any) -> None:
        binding = ctx.binding
        name = f"{ctx.params.get('prefix', '')}{binding.agent_id}"
        try:
            key = ctx.reveal(SecretRef(name=name)).strip()
        except SecretMissing:
            raise RuntimeError(f"the secret {name!r} (the app key of agent {binding.agent_id!r}) is missing") from None
        client = self.client_factory(key, str(ctx.params.get("python") or ""), ctx.host_env)
        body = json.dumps(_card(binding)).encode()

        class Card(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                return

        server = HTTPServer(("127.0.0.1", 0), Card)
        new_thread(server.serve_forever, name="identity-service-card", daemon=True).start()
        try:
            client.issue_badge(f"http://127.0.0.1:{server.server_address[1]}")
        except Exception as exc:
            raise RuntimeError(f"the Identity Service badge call failed ({type(exc).__name__})") from None
        finally:
            server.shutdown()
            server.server_close()
        ctx.log.info("issued a badge for agent %s", binding.agent_id)


def _card(binding: Any) -> dict[str, Any]:
    """The agent's card as the exposure serves it (else built from its binding), named like its app, with its did."""
    card = dict(binding.card or {})
    card["name"] = binding.agent_id
    card.setdefault("description", binding.description or binding.agent_id)
    card.setdefault("url", binding.a2a_url or f"slim://{binding.address or binding.agent_id}")
    card.setdefault("version", binding.version or "0.1.0")
    caps = dict(card.get("capabilities") or {})
    exts = [e for e in caps.get("extensions") or [] if e.get("uri") != DID_EXT]
    if binding.did:
        exts.append({"uri": DID_EXT, "required": False, "params": {"did": binding.did}})
    caps["extensions"] = exts
    card["capabilities"] = caps
    card.setdefault("protocolVersion", "0.3.0")
    card.setdefault("defaultInputModes", ["text/plain"])
    card.setdefault("defaultOutputModes", ["text/plain"])
    card.setdefault("skills", [])
    return card
