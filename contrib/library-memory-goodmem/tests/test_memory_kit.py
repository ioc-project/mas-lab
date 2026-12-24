#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The memory conformance kit, run on the GoodMem backend against a small in-process GoodMem service."""

from __future__ import annotations

import base64
import json
import re
from itertools import count
from uuid import uuid4

import httpx
import pytest
from mas.library.memory_goodmem import goodmem
from mas.runtime.secrets import SecretResolver, set_process_resolver
from mas.testkit.contracts.memory import MemoryConformance, MemorySubject
from secret_fakes import MemorySecretStore

AUDIT = {"createdAt": 1, "updatedAt": 1, "createdById": "u", "updatedById": "u"}


def _doubles(value):
    """What GoodMem does to metadata (it keeps a Struct): every number is a double, 1 comes back as 1.0."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, list):
        return [_doubles(v) for v in value]
    if isinstance(value, dict):
        return {k: _doubles(v) for k, v in value.items()}
    return value


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


class FakeGoodMem:
    """Create, get, batch get and retrieve over one space; a memory is indexed as soon as it is created.

    It answers as the real service does: metadata numbers are doubles, a blank search is refused with a 400, and a
    search returns the nearest memories (by the words they share) whether or not they are related to the query.
    """

    def __init__(self, space: str) -> None:
        self.space = space
        self.memories: dict[str, dict] = {}
        self.ids = count(1)

    def _view(self, m: dict, content: bool) -> dict:
        view = {k: v for k, v in m.items() if k != "text"}
        if content:
            view["originalContent"] = base64.b64encode(m["text"].encode()).decode()
        return view

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, body = request.url.path, (json.loads(request.content) if request.content else {})
        if path == "/v1/memories" and request.method == "POST":
            mid = body.get("memoryId") or str(uuid4())
            if mid in self.memories:
                return httpx.Response(409, json={"error": "exists"})
            self.memories[mid] = {
                **AUDIT,
                "memoryId": mid,
                "spaceId": self.space,
                "contentType": "text/plain",
                "processingStatus": "COMPLETED",
                "pageImageStatus": "NOT_REQUESTED",
                "pageImageCount": 0,
                "metadata": _doubles(body.get("metadata") or {}),
                "text": body["originalContent"],
            }
            return httpx.Response(201, json=self._view(self.memories[mid], False))
        if path == "/v1/memories:batchGet":
            results = [
                {"success": True, "memory": self._view(self.memories[i], True)}
                if i in self.memories
                else {"success": False, "memoryId": i, "error": {"code": 5, "message": "not found"}}
                for i in body["memoryIds"]
            ]
            return httpx.Response(200, json={"results": results})
        if path == "/v1/memories:retrieve":
            query = str(body["message"]).strip("\x00 \t\r\n")
            if not query:
                refusal = {"errors": [{"field": "message", "message": "Message field is required"}]}
                return httpx.Response(400, json=refusal)
            asked = _words(query)

            def nearness(m: dict) -> float:
                held = _words(m["text"])
                return len(asked & held) / len(asked | held) if asked | held else 0.0

            # the nearest first; memories as near as each other come in the order of their ids, as in the service
            hits = sorted(self.memories.values(), key=lambda m: (nearness(m), m["memoryId"]), reverse=True)
            records = []
            for n, m in enumerate(hits[: body["requestedSize"]]):
                chunk = {
                    **AUDIT,
                    "memoryId": m["memoryId"],
                    "chunkId": m["memoryId"],
                    "chunkSequenceNumber": 0,
                    "chunkText": m["text"].rstrip("\n") + "\n",  # the chunker ends every chunk with one line break
                    "vectorStatus": "COMPLETED",
                }
                score = -1.0 + nearness(m)
                hit = {"chunk": chunk, "memoryIndex": n, "resultSetId": m["memoryId"], "relevanceScore": score}
                records.append({"retrievedItem": {"chunk": hit}})
                records.append({"memoryDefinition": self._view(m, False)})
            return httpx.Response(200, text="\n".join(map(json.dumps, records)))
        match = re.fullmatch(r"/v1/memories/([^/]+)", path)
        if match and request.method == "DELETE":
            self.memories.pop(match[1], None)
            return httpx.Response(204)
        if match and match[1] in self.memories:
            return httpx.Response(200, json=self._view(self.memories[match[1]], True))
        return httpx.Response(404, json={"error": "not found"})


SERVICES: dict[str, httpx.MockTransport] = {}


def make_backend() -> goodmem.GoodMemMemoryProvider:
    """A provider on a service and space of its own, so two of them share nothing."""
    space = str(uuid4())
    url = f"https://{space}.goodmem.example"
    SERVICES[url] = httpx.MockTransport(FakeGoodMem(space))
    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": "k"}})))
    return goodmem.GoodMemMemoryProvider(
        url=url, space_id=space, api_key={"secret": "goodmem"}, agent_id="agent-one", name="facts"
    )


@pytest.fixture(autouse=True)
def _services(monkeypatch):
    monkeypatch.setattr(goodmem, "httpx_client_kwargs_for", lambda url: {"transport": SERVICES[url]})


def sibling(backend: goodmem.GoodMemMemoryProvider) -> goodmem.GoodMemMemoryProvider:
    """A second provider on the same service and space."""
    return goodmem.GoodMemMemoryProvider(
        url=backend.url,
        space_id=str(backend.space_id),
        api_key={"secret": "goodmem"},
        agent_id=backend.agent_id,
        name=backend.name,
    )


def other_agent(backend: goodmem.GoodMemMemoryProvider) -> goodmem.GoodMemMemoryProvider:
    """A provider for another agent on the same service and space."""
    return goodmem.GoodMemMemoryProvider(
        url=backend.url,
        space_id=str(backend.space_id),
        api_key={"secret": "goodmem"},
        agent_id="agent-two",
        name=backend.name,
    )


def failing(secret: str) -> goodmem.GoodMemMemoryProvider:
    """A provider whose service refuses every call, holding ``secret`` as its API key."""
    url = f"https://{uuid4()}.goodmem.example"
    SERVICES[url] = httpx.MockTransport(lambda request: httpx.Response(403, json={"error": "key refused"}))
    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": secret}})))
    return goodmem.GoodMemMemoryProvider(url=url, space_id=str(uuid4()), api_key={"secret": "goodmem"})


class TestGoodMemMemory(MemoryConformance):
    plugin_class = goodmem.GoodMemMemoryProvider
    failing = staticmethod(failing)
    sibling = staticmethod(sibling)
    other_agent = staticmethod(other_agent)

    def make_plugin(self):
        return make_backend()

    def _subject(self):
        # The contract passes the query as a dict; the kit's default passes keywords.
        def read(p, search, limit=None):
            return p.read_memory("semantic", {"search": search, **({} if limit is None else {"limit": limit})})

        return MemorySubject(
            self.make_plugin, "goodmem", read=read, failing=failing, sibling=sibling, other_agent=other_agent
        )
