#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The remote call wire, version 1: one request document and one answer document, plain JSON.

Pure code. It knows no transport and no contract: ``contract`` and ``method`` are names the two ends agree on.

Request: ``v``, ``id``, ``contract``, ``method``, ``params`` and ``deadline`` (epoch seconds: after it the sender no
longer waits, and the remote end may drop what it holds for this request). Answer: ``v``, ``id`` (the request's),
``ok`` and, when ``ok`` is true, an optional ``result``, else ``error`` (``code`` and ``message``).

Every parse is strict and bounded: a document over ``max_bytes``, a repeated key, an unknown key or a wrong type is
refused with a fixed message that never quotes the input.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from typing import Any

VERSION = 1
MAX_BYTES = 64 * 1024

_NAME = re.compile(r"^[A-Za-z0-9._/-]{1,64}$")
_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_REQUEST_KEYS = frozenset({"v", "id", "contract", "method", "params", "deadline"})
_ANSWER_KEYS = frozenset({"v", "id", "ok", "result", "error"})
_ERROR_KEYS = frozenset({"code", "message"})


class WireError(ValueError):
    """A document is not a valid version 1 document. The message is fixed and never quotes the input."""


def new_id() -> str:
    return uuid.uuid4().hex


def encode(doc: dict[str, Any], *, max_bytes: int = MAX_BYTES) -> bytes:
    """The compact UTF-8 JSON of a document; ``WireError`` when it is over ``max_bytes``."""
    data = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > max_bytes:
        raise WireError(f"document is over the {max_bytes} byte limit")
    return data


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise WireError("a key is repeated")
        out[key] = value
    return out


def _decode(data: bytes | str, max_bytes: int, keys: frozenset[str]) -> dict[str, Any]:
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    if len(raw) > max_bytes:
        raise WireError(f"document is over the {max_bytes} byte limit")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_refuse_constant)
    except WireError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise WireError("document is not JSON") from None
    if not isinstance(doc, dict):
        raise WireError("document is not an object")
    if unknown := set(doc) - keys:
        raise WireError(f"unknown key {sorted(unknown)[0][:32]!r}")
    if doc.get("v") != VERSION or isinstance(doc.get("v"), bool):
        raise WireError(f"v must be {VERSION}")
    if not isinstance(doc.get("id"), str) or not _ID.match(doc["id"]):
        raise WireError("id is missing or is not 1 to 128 of letters, digits, '.', '_' and '-'")
    return doc


def _refuse_constant(_name: str) -> Any:
    raise WireError("document is not JSON")


def request(
    contract: str,
    method: str,
    params: dict[str, Any],
    *,
    deadline: float,
    id: str | None = None,  # noqa: A002
) -> dict[str, Any]:
    """A valid request document."""
    doc = {
        "v": VERSION,
        "id": id or new_id(),
        "contract": contract,
        "method": method,
        "params": params,
        "deadline": deadline,
    }
    _check_request(doc)
    return doc


def _check_request(doc: dict[str, Any]) -> None:
    for field in ("contract", "method"):
        if not isinstance(doc.get(field), str) or not _NAME.match(doc[field]):
            raise WireError(f"{field} is missing or is not 1 to 64 of letters, digits, '.', '_', '/' and '-'")
    if not isinstance(doc.get("params"), dict):
        raise WireError("params must be an object")
    deadline = doc.get("deadline")
    if isinstance(deadline, bool) or not isinstance(deadline, (int, float)) or not math.isfinite(deadline):
        raise WireError("deadline must be a number of seconds since the epoch")


def parse_request(data: bytes | str, *, max_bytes: int = MAX_BYTES) -> dict[str, Any]:
    """The validated request in ``data``; for the remote end."""
    doc = _decode(data, max_bytes, _REQUEST_KEYS)
    if set(doc) != _REQUEST_KEYS:
        raise WireError("a request has v, id, contract, method, params and deadline")
    _check_request(doc)
    return doc


def answer(id: str, *, result: Any = None, error: tuple[str, str] | None = None) -> dict[str, Any]:  # noqa: A002
    """An answer document to the request ``id``: ``result`` when ``error`` is None, else ``(code, message)``."""
    if error is not None:
        return {"v": VERSION, "id": id, "ok": False, "error": {"code": error[0], "message": error[1]}}
    doc: dict[str, Any] = {"v": VERSION, "id": id, "ok": True}
    if result is not None:
        doc["result"] = result
    return doc


def parse_answer(data: bytes | str, *, expect_id: str, max_bytes: int = MAX_BYTES) -> dict[str, Any]:
    """The validated answer to the request ``expect_id``. An answer for another id is a ``WireError``."""
    doc = _decode(data, max_bytes, _ANSWER_KEYS)
    if doc["id"] != expect_id:
        raise WireError("the answer is for another request")
    if not isinstance(doc.get("ok"), bool):
        raise WireError("ok must be true or false")
    if doc["ok"]:
        if "error" in doc:
            raise WireError("an answer that is ok has no error")
    else:
        error = doc.get("error")
        if "result" in doc or not isinstance(error, dict) or set(error) != _ERROR_KEYS:
            raise WireError("an answer that is not ok has an error (code, message) and no result")
        if not all(isinstance(error[key], str) for key in _ERROR_KEYS):
            raise WireError("error code and message are text")
    return doc
