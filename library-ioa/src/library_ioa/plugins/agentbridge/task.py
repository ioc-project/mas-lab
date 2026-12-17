#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""layer/agentbridge-task: the task header of the AGNTCY agentbridge, written on send and read on receive.

The agentbridge (a Rust project) sends a task it delegates as one text::

    task_id: <id>
    pattern: <class>
    epoch: <number>
    body:
    <the text>

and a listener cuts everything up to the first ``body:`` line before it hands the text to its harness (and, before
that, the credential layer ``POLIS-VP/1`` that may sit in front of the task). This layer sits
above the identity layer, so the header is inside what the identity seal covers:

* **send**: the text becomes that header and the text. The fields come from the send's ``fields``
  (``x.agentbridge.task_id``, ``x.agentbridge.pattern``, ``x.agentbridge.epoch``, taken out of the map), else the layer
  params (``pattern``, ``epoch``), else the send's context id (the task id).
* **receive**: the credential layer, if any, is dropped; a text that has such a header reaches the agent as its body,
  and the three fields are in the message ``fields`` under the same names. Any other text is passed on unchanged. A
  field of those names that came with the message is dropped first: only a header this layer read can set one.

Replies carry no header: the agentbridge listener hands its harness the whole text when there is none.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, NamedTuple

import jsonschema
from mas.library.standard.lib.stack import Envelope, Handler, Layer, StackError

_PREFIX = "x.agentbridge."
TASK_ID, PATTERN, EPOCH = (f"{_PREFIX}{name}" for name in ("task_id", "pattern", "epoch"))
_EPOCH_MAX = (1 << 64) - 1  # a u64 in the agentbridge
_BODY = "\nbody:\n"
_VP_MAGIC, _VP_FIELD, _VP_MAX = (
    b"POLIS-VP/1\n",
    b"vp_token: ",
    8192,
)  # polis_identity vp_layer.rs, polis_did VP_MAX_BYTES

#: The three fields of the header, as the agentbridge writes them: a task id is any text (the Rust ``String``) that does
#: not contain the line that ends the header, a pattern is the name of a class (``Preference``, ``Cascade``,
#: ``Resource``, ``Development``, ``Unmapped`` today; not a fixed list here, the agentbridge adds classes), an epoch is
#: a ``u64``.
HEADER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["task_id", "pattern", "epoch"],
    "properties": {
        "task_id": {"type": "string", "not": {"pattern": r"\nbody:(\n|$)"}},
        "pattern": {"type": "string", "pattern": r"^[A-Za-z]+\Z"},
        "epoch": {"type": "integer", "minimum": 0, "maximum": _EPOCH_MAX},
    },
}
PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "pattern": HEADER_SCHEMA["properties"]["pattern"],
        "epoch": HEADER_SCHEMA["properties"]["epoch"],
    },
    "examples": [{"pattern": "Development"}, {"pattern": "Cascade", "epoch": 3}],
}
_HEADER_VALIDATOR = jsonschema.Draft7Validator(HEADER_SCHEMA)


class TaskHeader(NamedTuple):
    task_id: str
    pattern: str
    epoch: int


def frame(header: TaskHeader, body: str) -> str:
    """The text the agentbridge sends for ``body`` (its ``render_task_message``); ``ValueError`` for a bad field."""
    problem = next(iter(_HEADER_VALIDATOR.iter_errors(header._asdict())), None)
    if problem is not None:
        raise ValueError(f"task header: {'.'.join(map(str, problem.path)) or 'header'} {problem.message}")
    return f"task_id: {header.task_id}\npattern: {header.pattern}\nepoch: {header.epoch}{_BODY}{body}"


def unframe(text: str) -> tuple[TaskHeader, str] | None:
    """``(header, body)`` of a text the agentbridge listener would cut, else ``None`` (pass it on as it is).

    The listener cuts at the first ``\\nbody:\\n`` and keeps the whole text when there is none. A header is read when
    what comes before that line starts with ``task_id: `` and ends with ``pattern`` and ``epoch`` lines (found from the
    end, so a task id may hold line breaks, as the Rust sender lets it).
    """
    head, found, body = text.partition(_BODY)
    if not found or not head.startswith("task_id: "):
        return None
    rest, has_epoch, epoch = head[len("task_id: ") :].rpartition("\nepoch: ")
    task_id, has_pattern, pattern = rest.rpartition("\npattern: ")
    if not (has_epoch and has_pattern and epoch.isascii() and epoch.isdigit()):
        return None
    header = TaskHeader(task_id, pattern, int(epoch))
    return (header, body) if _HEADER_VALIDATOR.is_valid(header._asdict()) else None


def strip_credential(text: str) -> str:
    """``text`` without the credential layer (``POLIS-VP/1``) the agentbridge puts between the binding and the task.

    The agentbridge listener splits it off before it reads the task, with or without a credential gate, so a token
    never reaches the model. Here the token is dropped unread (this layer has no gate). ``ValueError`` for a layer that
    is cut, too long (8192 bytes), or has no token, as the listener refuses one. A text with no layer is returned
    as it is.
    """
    raw = text.encode()
    if not raw.startswith(_VP_MAGIC):
        return text
    start = len(_VP_MAGIC)
    line = raw[start : min(len(raw), _VP_MAX + 1)]
    if not line.startswith(_VP_FIELD):
        raise ValueError("the credential layer has no vp_token")
    line = line[len(_VP_FIELD) :]
    length = line.find(b"\n")
    if length < 0:
        raise ValueError("the credential layer is cut or too long")
    end = start + len(_VP_FIELD) + length + 2
    if end > _VP_MAX:
        raise ValueError("the credential layer is too long")
    if raw[end - 1 : end] != b"\n":
        raise ValueError("the credential layer is cut or has no blank line")
    try:
        token = line[:length].decode()
    except UnicodeDecodeError:
        raise ValueError("the vp_token is not text") from None
    if not token:
        raise ValueError("the vp_token is empty")
    return raw[end:].decode(errors="replace")


class AgentbridgeTaskLayer(Layer):
    """Writes the task header on send and reads it on receive. Put it above the identity layer."""

    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = PARAMS_SCHEMA

    def __init__(self, **params: Any) -> None:
        super().__init__()
        problem = next(iter(jsonschema.Draft7Validator(PARAMS_SCHEMA).iter_errors(params)), None)
        if problem is not None:
            raise StackError(f"agentbridge-task: params: {problem.message}")
        self._pattern = str(params.get("pattern", ""))
        self._epoch = int(params.get("epoch", 0))

    def _header(self, envelope: Envelope) -> TaskHeader:
        fields = envelope.meta.get("fields") or {}
        task_id = fields.get(TASK_ID) or envelope.meta.get("context_id") or ""
        pattern = fields.get(PATTERN) or self._pattern
        epoch = fields.get(EPOCH, self._epoch)
        if not pattern or not task_id:
            raise StackError(
                "agentbridge-task: a send needs a task id (the field x.agentbridge.task_id or a context id) "
                "and a pattern (the field x.agentbridge.pattern or the layer param)"
            )
        try:
            return TaskHeader(str(task_id), str(pattern), int(epoch))
        except ValueError:
            raise StackError("agentbridge-task: the epoch is not a number") from None

    async def asend(self, envelope: Envelope) -> Any:
        if not isinstance(envelope.payload, str):
            return await super().asend(envelope)
        try:
            text = frame(self._header(envelope), envelope.payload)
        except ValueError as exc:
            raise StackError(f"agentbridge-task: {exc}") from None
        fields = _without_ours(envelope.meta.get("fields"))
        return await super().asend(envelope.with_(payload=text, meta={"fields": fields}))

    def serve(self, handler: Handler) -> Handler:
        async def read(envelope: Envelope) -> Any:
            fields = _without_ours(envelope.meta.get("fields"))
            text = envelope.payload
            if isinstance(text, str):
                try:
                    text = strip_credential(text)
                except ValueError as exc:
                    raise StackError(f"agentbridge-task: {exc}") from None
            found = unframe(text) if isinstance(text, str) else None
            if found is None and text != envelope.payload:
                envelope = envelope.with_(payload=text)
                replace = envelope.meta.get("replace_text")
                if callable(replace):
                    replace(text)
            if found is not None:
                header, body = found
                fields.update({TASK_ID: header.task_id, PATTERN: header.pattern, EPOCH: str(header.epoch)})
                replace = envelope.meta.get("replace_text")
                if callable(replace):  # a transport that keeps the message keeps what the agent got
                    replace(body)
                envelope = envelope.with_(payload=body)
            return await handler(envelope.with_(meta={"fields": fields}))

        return read


def _without_ours(fields: Mapping[str, str] | None) -> dict[str, str]:
    """The message fields without the ones this layer owns."""
    return {key: value for key, value in dict(fields or {}).items() if not key.startswith(_PREFIX)}
