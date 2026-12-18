#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``agent_expose`` over the ``generic-stdio`` protocol of the AGNTCY agentbridge.

The agentbridge starts this process and talks to it over pipes: one JSON request per line on stdin, one JSON answer
per line on stdout. Only protocol lines go to stdout; everything else goes to stderr.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from typing import Any, BinaryIO

from mas.library.standard.lib.comm.receive_host import run_once
from mas.runtime.spec.endpoint_usage import usage_listens

logger = logging.getLogger(__name__)

PROTOCOL = "agentbridge-stdio"
# Defaults of the Application row's ``max_request_bytes`` and ``max_response_bytes`` (the schema validates them).
DEFAULT_MAX_REQUEST_BYTES = 1024 * 1024  # a longer request line is dropped
DEFAULT_MAX_RESPONSE_BYTES = 64 * 1024 - 1  # the agentbridge refuses a response line of 64 KiB or more
TRUNCATED = " [truncated]"
_ENDPOINT_KEYS = {"protocol", "usage", "expose", "max_request_bytes", "max_response_bytes"}


def _packet(source_agent: str) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "source_agent": source_agent,
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "conversation": [],
        "code_context": {"files": [], "git_diff": None, "active_file": None, "project_root": None},
        "artifacts": [],
    }


def response_line(answer: dict[str, Any], max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> bytes:
    """One response line (without its newline) of at most ``max_bytes`` bytes: a text that is too long is cut."""
    line = json.dumps(answer)
    while len(line) > max_bytes and isinstance(answer.get("data"), str):
        answer = {**answer, "data": answer["data"][: int(len(answer["data"]) * 0.8)] + TRUNCATED}
        line = json.dumps(answer)
    return line.encode()


def _text_of(result: Any) -> str:
    """The agent's answer as text: the ``text`` of a result dict, a string, or the chunks of a stream."""
    if isinstance(result, dict):
        return str(result.get("text") or "")
    if isinstance(result, str):
        return result
    return "".join(str(getattr(chunk, "text", chunk)) for chunk in result or ())


class AgentbridgeStdioApp:
    """One agent behind the line protocol. ``serve`` reads requests from a stream and writes the answers to another."""

    def __init__(
        self,
        manifest: dict[str, Any],
        handler: Callable[..., Any],
        card: dict[str, Any],
        *,
        max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        self.card = card
        self.max_request_bytes = max_request_bytes
        self.max_response_bytes = max_response_bytes
        self.name = str((manifest.get("metadata") or {}).get("name") or "agent")
        self._handler = handler
        self._default_context = f"stdio-{uuid.uuid4().hex}"
        self._seen: OrderedDict[Any, Any] = OrderedDict()
        self._lock = threading.Lock()

    def respond(self, request: object) -> dict[str, Any]:
        """The answer to one parsed request."""
        cmd = request.get("cmd") if isinstance(request, dict) else None
        if cmd == "snapshot":
            return {"ok": True, "data": _packet(self.name)}
        if cmd == "inject":
            if not isinstance(request.get("context"), dict):
                return {"ok": False, "error": "inject needs a context object"}
            return {"ok": True}
        if cmd == "execute":
            return self._execute(request)
        return {"ok": False, "error": f"unknown cmd: {str(cmd)[:40]!r}"}

    def _execute(self, request: dict[str, Any]) -> dict[str, Any]:
        prompt = request.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return {"ok": False, "error": "execute needs a prompt"}
        context_id = request.get("context_id", self._default_context)
        if not isinstance(context_id, str) or not context_id or context_id.startswith("own."):
            return {"ok": False, "error": "execute needs a plain context_id"}
        message_id = request.get("message_id")
        if message_id is not None and not isinstance(message_id, str):
            return {"ok": False, "error": "message_id must be a string"}

        def run() -> str:
            result = self._handler(prompt, turn_id=message_id or str(uuid.uuid4()), context_id=context_id)
            return _text_of(result)

        try:
            # a message id run again in the same conversation is the first run's answer
            text = run_once(self._seen, self._lock, (context_id, message_id), run) if message_id else run()
        except Exception:
            logger.exception("the agent failed on an execute request")
            return {"ok": False, "error": "the agent failed"}
        return {"ok": True, "data": text}

    def respond_to_line(self, raw: bytes) -> dict[str, Any]:
        try:
            return self.respond(json.loads(raw))
        except (ValueError, RecursionError):
            return {"ok": False, "error": "request is not JSON"}
        except Exception:  # the loop outlives one bad request
            logger.exception("a request failed")
            return {"ok": False, "error": "internal error"}

    def serve(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        """Answer each request line until EOF; a closed output ends it quietly."""
        while True:
            raw = stdin.readline(self.max_request_bytes + 1)
            if not raw:
                return
            if len(raw) > self.max_request_bytes and not raw.endswith(b"\n"):
                while (rest := stdin.readline(self.max_request_bytes)) and not rest.endswith(b"\n"):
                    pass  # drop the rest of the line
                answer: dict[str, Any] = {"ok": False, "error": "request line too long"}
            else:
                answer = self.respond_to_line(raw)
            try:
                stdout.write(response_line(answer, self.max_response_bytes) + b"\n")
                stdout.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    def close(self) -> None:
        self._seen.clear()


@contextlib.contextmanager
def claimed_stdout() -> Iterator[BinaryIO]:
    """The real stdout as a binary stream for protocol lines; file descriptor 1 and ``sys.stdout`` go to stderr.

    A ``print`` of the agent or of a library then lands on stderr and cannot corrupt a protocol line."""
    with contextlib.suppress(OSError, ValueError):
        sys.stdout.flush()
    protocol_fd = os.dup(1)
    saved = sys.stdout
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    stream = os.fdopen(protocol_fd, "wb", closefd=True)
    try:
        yield stream
    finally:
        sys.stdout = saved
        os.dup2(stream.fileno(), 1)
        with contextlib.suppress(OSError, ValueError):  # a closed pipe
            stream.close()


class AgentbridgeStdioExposure:
    """``agent_expose`` plugin: the process itself is the server, over its stdin and stdout."""

    bad_settings = (
        {"endpoint": {"protocol": "a2a", "usage": "listen"}},
        {"endpoint": {"protocol": PROTOCOL, "usage": "connect"}},
        {"endpoint": {"protocol": PROTOCOL, "usage": "listen", "url": "http://127.0.0.1:9100"}},
    )
    good_settings = ({}, {"endpoint": {"protocol": PROTOCOL, "usage": "listen"}})
    # the conformance kit calls this exposure through its line client, not over HTTP
    kit_client = "stdio"

    def __init__(
        self,
        *,
        endpoint: dict[str, Any] | None = None,
        stdin: BinaryIO | None = None,
        stdout: BinaryIO | None = None,
    ) -> None:
        if endpoint is not None:
            self._check_endpoint(endpoint)
        self._stdin = stdin
        self._stdout = stdout
        row = endpoint or {}
        self.max_request_bytes = int(row.get("max_request_bytes", DEFAULT_MAX_REQUEST_BYTES))
        self.max_response_bytes = int(row.get("max_response_bytes", DEFAULT_MAX_RESPONSE_BYTES))

    @staticmethod
    def _check_endpoint(endpoint: dict[str, Any]) -> None:
        if endpoint.get("protocol") != PROTOCOL:
            raise ValueError(f"this exposure needs an Application endpoint with protocol: {PROTOCOL}")
        usage = endpoint.get("usage")
        if not (usage_listens(usage) if usage is not None else endpoint.get("expose") is True):
            raise ValueError("the Application endpoint must set usage: listen or [connect, listen]")
        extra = sorted(set(endpoint) - _ENDPOINT_KEYS)
        if extra:
            raise ValueError(f"the endpoint has no address or other settings besides the two limits; remove {extra}")

    def card_for(self, manifest: dict[str, Any]) -> dict[str, Any]:
        """What this exposure says about the agent, as plain data. Known before it serves."""
        spec = manifest.get("spec") or {}
        return {
            "name": str((manifest.get("metadata") or {}).get("name") or "agent"),
            "description": str(spec.get("description") or ""),
            "protocol": "agentbridge-generic-stdio",
            "commands": ["snapshot", "inject", "execute"],
        }

    def build_app(self, manifest: dict[str, Any], handler: Callable[..., Any]) -> AgentbridgeStdioApp:
        return AgentbridgeStdioApp(
            manifest,
            handler,
            self.card_for(manifest),
            max_request_bytes=self.max_request_bytes,
            max_response_bytes=self.max_response_bytes,
        )

    def serve_blocking(self, manifest: dict[str, Any], handler: Callable[..., Any]) -> None:
        app = self.build_app(manifest, handler)
        stdin = self._stdin or sys.stdin.buffer
        try:
            if self._stdout is not None:
                app.serve(stdin, self._stdout)
            else:
                with claimed_stdout() as out:
                    app.serve(stdin, out)
        finally:
            app.close()

    def serve_background(self, manifest: dict[str, Any], handler: Callable[..., Any]) -> Any:
        raise RuntimeError("agentbridge-stdio is served only by mas-ctl serve: it owns stdin and stdout")
