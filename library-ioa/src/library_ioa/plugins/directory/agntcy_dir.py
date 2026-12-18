#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``agntcy-dir``: an ``agent_directory`` plugin over the AGNTCY Directory, through its official Python client.

It wraps ``agntcy-dir`` (``agntcy.dir_sdk.client``, ``Client`` and ``Config``), an optional dependency imported only
when the first call needs a client. The client's gRPC stubs are called with a deadline (``timeout_s``): the client's
own methods take none. ``search`` is a ``SearchCIDs`` query followed by one ``Pull`` of those records, ``publish`` is a
store ``Push`` and ``withdraw`` is a store ``Delete``. A record id is the Directory's content id (CID).

The plugin reads no environment and builds the client from its params only. A failure is a ``DirectoryError`` that names
the call and the gRPC status, never the Directory's own text.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from fnmatch import fnmatchcase
from typing import Any, ClassVar, Protocol

from mas.ctl.directory import PUBLISH, SEARCH, WITHDRAW, DirectoryError, check_query
from mas.library.standard.lib.identity.rules import validate
from mas.runtime.secrets import SecretRef

_CID = re.compile(r"[A-Za-z0-9]{8,128}")
_GLOB = re.compile(r"[*?\[]")
_SECRET = "auth_token"
_NEEDS = {  # what each auth_mode needs besides the server address
    "x509": ("spiffe_socket_path",),
    "jwt": ("spiffe_socket_path", "jwt_audience"),
    "tls": ("tls_ca_file", "tls_cert_file", "tls_key_file"),
    "oidc": (_SECRET,),
}
_STRINGS = ("spiffe_socket_path", "jwt_audience", "tls_ca_file", "tls_cert_file", "tls_key_file", "tls_server_name")

PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "server_address": {
            "type": "string",
            "minLength": 1,
            "default": "127.0.0.1:8888",
            "description": "host:port of the Directory server.",
        },
        "auth_mode": {
            "enum": ["", "x509", "jwt", "tls", "oidc"],
            "default": "",
            "description": "How the client authenticates. Empty is a plaintext channel, for a local Directory.",
        },
        _SECRET: {"x-secret": True, "description": "Pre-issued access token (oidc), as a secret reference."},
        "spiffe_socket_path": {
            "type": "string",
            "default": "",
            "description": "SPIFFE Workload API socket (x509, jwt).",
        },
        "jwt_audience": {"type": "string", "default": "", "description": "Audience of the JWT-SVID (jwt)."},
        "tls_ca_file": {"type": "string", "default": "", "description": "CA bundle (tls)."},
        "tls_cert_file": {"type": "string", "default": "", "description": "Client certificate (tls)."},
        "tls_key_file": {"type": "string", "default": "", "description": "Client key (tls)."},
        "tls_server_name": {
            "type": "string",
            "default": "",
            "description": "Server name to verify, when not the host.",
        },
        "tls_skip_verify": {"type": "boolean", "default": False, "description": "Skip server certificate checks."},
        "spiffe_svid_timeout_s": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 600,
            "default": 30,
            "description": "Seconds to wait for the first X.509-SVID (x509).",
        },
        "timeout_s": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 300,
            "default": 30,
            "description": "Deadline of each call, in seconds.",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 1000,
            "default": 100,
            "description": "Most records one search returns.",
        },
    },
    "allOf": [
        {
            "if": {"required": ["auth_mode"], "properties": {"auth_mode": {"const": mode}}},
            "then": {"required": list(need)},
        }
        for mode, need in _NEEDS.items()
    ],
    "examples": [{"server_address": "127.0.0.1:8888"}],
}
DEFAULTS = {k: v["default"] for k, v in PARAMS_SCHEMA["properties"].items() if "default" in v}


class Backend(Protocol):
    """What the plugin needs of a Directory client: four calls on plain data."""

    def cids(self, query: list[tuple[str, str]], limit: int) -> list[str]: ...
    def pull(self, cids: list[str]) -> list[dict[str, Any]]: ...
    def push(self, record: dict[str, Any]) -> str: ...
    def delete(self, cid: str) -> None: ...


Factory = Callable[[Mapping[str, Any], float], Backend]


def _plain(value: Any) -> Any:
    """A protobuf Struct holds every number as a float: give back the integers."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _status(exc: BaseException) -> str | None:
    """The gRPC status name of ``exc``, or None when it is not a gRPC error."""
    code = getattr(exc, "code", None)
    if not callable(code):
        return None
    try:
        name = getattr(code(), "name", None)
    except Exception:  # noqa: BLE001
        return None
    return name if isinstance(name, str) else None


class SdkBackend:
    """The ``agntcy-dir`` client behind :class:`Backend`. Needs the SDK; contacts the server on each call only."""

    def __init__(self, settings: Mapping[str, Any], timeout: float, client: Any = None) -> None:
        from agntcy.dir_sdk.client import Client, Config
        from agntcy.dir_sdk.models import core_v1, search_v1

        self._core, self._search, self._timeout = core_v1, search_v1, timeout
        self._client = client if client is not None else Client(Config(**settings))

    def _types(self) -> dict[str, Any]:
        q = self._search
        return {
            "name": q.RECORD_QUERY_TYPE_NAME,
            "version": q.RECORD_QUERY_TYPE_VERSION,
            "author": q.RECORD_QUERY_TYPE_AUTHOR,
            "skill": q.RECORD_QUERY_TYPE_SKILL_NAME,
            "domain": q.RECORD_QUERY_TYPE_DOMAIN_NAME,
        }

    def cids(self, query: list[tuple[str, str]], limit: int) -> list[str]:
        types = self._types()
        request = self._search.SearchCIDsRequest(
            queries=[self._search.RecordQuery(type=types[field], value=value) for field, value in query], limit=limit
        )
        return [r.record_cid for r in self._client.search_client.SearchCIDs(request, timeout=self._timeout)]

    def pull(self, cids: list[str]) -> list[dict[str, Any]]:
        from google.protobuf import json_format

        refs = [self._core.RecordRef(cid=c) for c in cids]
        stream = self._client.store_client.Pull(iter(refs), timeout=self._timeout)
        return [_plain(json_format.MessageToDict(r.data)) for r in stream]

    def push(self, record: dict[str, Any]) -> str:
        from google.protobuf import json_format, struct_pb2

        message = self._core.Record(data=json_format.ParseDict(record, struct_pb2.Struct()))
        refs = list(self._client.store_client.Push(iter([message]), timeout=self._timeout))
        if len(refs) != 1:
            raise DirectoryError("agntcy-dir publish: the Directory returned no id")
        return refs[0].cid

    def delete(self, cid: str) -> None:
        try:
            self._client.store_client.Delete(iter([self._core.RecordRef(cid=cid)]), timeout=self._timeout)
        except Exception as exc:
            if _status(exc) != "NOT_FOUND":  # already gone is a success
                raise


def sdk_backend(settings: Mapping[str, Any], timeout: float) -> Backend:
    """The default factory: a client of the Directory, from ``Config`` keyword arguments."""
    return SdkBackend(settings, timeout)


class MemoryBackend:
    """A directory in memory, with the matching rules of the Directory (exact, or a glob). It contacts nothing: the
    kit and the tests run the plugin on it."""

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _match(field: str, want: str, record: Mapping[str, Any]) -> bool:
        if field == "author":
            have = [str(a) for a in record.get("authors") or []]
        elif field in ("skill", "domain"):
            have = [str(n.get("name")) for n in record.get(f"{field}s") or [] if isinstance(n, Mapping)]
        else:
            have = [str(record.get(field))]
        return any(fnmatchcase(h, want) if _GLOB.search(want) else h == want for h in have)

    def cids(self, query: list[tuple[str, str]], limit: int) -> list[str]:
        hits = [c for c, r in self.records.items() if all(self._match(f, v, r) for f, v in query)]
        return hits[:limit]

    def pull(self, cids: list[str]) -> list[dict[str, Any]]:
        return [copy.deepcopy(self.records[c]) for c in cids]

    def push(self, record: dict[str, Any]) -> str:
        cid = "baeare" + hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()[:40]
        self.records[cid] = copy.deepcopy(record)
        return cid

    def delete(self, cid: str) -> None:
        self.records.pop(cid, None)


def agent_record(cid: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """The search result for one OASF record: the record, its id, and its A2A url and card when it has them."""
    out: dict[str, Any] = {"name": "", "version": "", "authors": [], "skills": [], "domains": [], **record, "id": cid}
    a2a: dict[str, Any] = {}
    for module in record.get("modules") or []:
        if isinstance(module, Mapping) and module.get("name") == "integration/a2a":
            card = (module.get("data") or {}).get("card_data")
            if isinstance(card, Mapping):
                a2a["card"] = dict(card)
                if card.get("url"):
                    a2a["url"] = card["url"]
    for locator in record.get("locators") or []:
        if isinstance(locator, Mapping) and locator.get("type") == "url" and locator.get("urls") and "url" not in a2a:
            a2a["url"] = locator["urls"][0]
    if a2a:
        out["a2a"] = a2a
    return out


class AgntcyDir:
    kind: ClassVar[str] = "agntcy-dir"
    capabilities: ClassVar[frozenset[str]] = frozenset({SEARCH, PUBLISH, WITHDRAW})
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = PARAMS_SCHEMA

    def __init__(
        self, params: Mapping[str, Any], reveal: Callable[[SecretRef], str], client_factory: Factory | None = None
    ) -> None:
        problems = validate(dict(params), self.PARAMS_SCHEMA)
        if problems:
            raise DirectoryError(f"agntcy-dir: params {problems[0]}")
        self._params, self._reveal, self._factory = {**DEFAULTS, **params}, reveal, client_factory
        self._backend: Backend | None = None

    @classmethod
    def kit_stand_in(cls) -> AgntcyDir:
        """A working instance over a directory in memory, for the conformance kit and tests: it contacts nothing."""
        memory = MemoryBackend()
        return cls({}, lambda ref: "", client_factory=lambda settings, timeout: memory)

    def _settings(self) -> dict[str, Any]:
        p = self._params
        settings: dict[str, Any] = {k: p[k] for k in _STRINGS} | {
            "server_address": p["server_address"],
            "auth_mode": p["auth_mode"],
            "tls_skip_verify": p["tls_skip_verify"],
            "spiffe_svid_timeout": float(p["spiffe_svid_timeout_s"]),
        }
        if isinstance(p.get(_SECRET), SecretRef):
            settings["auth_token"] = self._reveal(p[_SECRET])
        return settings

    def _client(self, op: str) -> Backend:
        if self._backend is None:
            try:
                self._backend = (self._factory or sdk_backend)(self._settings(), float(self._params["timeout_s"]))
            except ImportError:
                raise DirectoryError(
                    f"agntcy-dir {op}: the agntcy-dir client is not installed "
                    "(pip install 'mas-lab-library-ioa[directory]')"
                ) from None
            except DirectoryError:
                raise
            except Exception:  # noqa: BLE001  (its text may name a value)
                raise DirectoryError(f"agntcy-dir {op}: the client could not be built") from None
        return self._backend

    def _run(self, op: str, call: Callable[[Backend], Any]) -> Any:
        client = self._client(op)
        try:
            return call(client)
        except DirectoryError:
            raise
        except Exception as exc:  # noqa: BLE001
            status = _status(exc)
            if status == "DEADLINE_EXCEEDED":
                raise DirectoryError(f"agntcy-dir {op}: timed out") from None
            reason = status.lower().replace("_", " ") if status else "failed"
            raise DirectoryError(f"agntcy-dir {op}: {reason}") from None  # its text may name a value

    def search(self, query: Mapping[str, str]) -> list[dict[str, Any]]:
        pairs = list(check_query(query).items())

        def go(client: Backend) -> list[dict[str, Any]]:
            cids = client.cids(pairs, int(self._params["limit"]))
            records = client.pull(cids) if cids else []
            if len(records) != len(cids):
                raise DirectoryError("agntcy-dir search: the Directory returned fewer records than it listed")
            return [agent_record(c, r) for c, r in zip(cids, records, strict=True)]

        return self._run("search", go)

    def publish(self, record: Mapping[str, Any]) -> str:
        cid = self._run("publish", lambda client: client.push(dict(record)))
        if not isinstance(cid, str) or not _CID.fullmatch(cid):
            raise DirectoryError("agntcy-dir publish: the Directory returned no id")
        return cid

    def withdraw(self, id: str) -> None:  # noqa: A002
        if not isinstance(id, str) or not _CID.fullmatch(id):
            raise DirectoryError("agntcy-dir withdraw: not a record id")
        self._run("withdraw", lambda client: client.delete(id))
