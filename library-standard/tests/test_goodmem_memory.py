#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""Exercise the provider through the GoodMem SDK, with an in-process HTTP transport."""

from __future__ import annotations

import base64
import json
from uuid import UUID, uuid5

import httpx
import pytest
from goodmem.errors import PermissionDeniedError
from mas.library.standard.plugins.memory import goodmem
from mas.runtime.secrets import SecretResolver, set_process_resolver
from mas.runtime.secrets.errors import SecretRefError
from secret_fakes import MemorySecretStore

SPACE = "02922ba9-2708-48f4-8762-559f88442f1c"
URL = "https://goodmem.example"
PARAMS = {"url": URL, "space_id": SPACE, "api_key": {"secret": "goodmem"}}
FACT = {"key": "f004", "content": "Daily budget: $200", "source": "profile"}
ID = str(uuid5(UUID(SPACE), "f004"))
AUDIT = {"createdAt": 1, "updatedAt": 1, "createdById": ID, "updatedById": ID}


def memory(status="COMPLETED"):
    return {
        **AUDIT,
        "memoryId": ID,
        "spaceId": SPACE,
        "contentType": "text/plain",
        "processingStatus": status,
        "pageImageStatus": "NOT_REQUESTED",
        "pageImageCount": 0,
        "metadata": {"mas_key": "f004", "source": "profile"},
    }


def mock_server(monkeypatch, handler):
    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": "test-key"}})))
    monkeypatch.setattr(goodmem, "httpx_client_kwargs_for", lambda url: {"transport": httpx.MockTransport(handler)})
    return goodmem.GoodMemMemoryProvider(**PARAMS)


def test_search_resolves_fact_keys_from_memory_definitions(monkeypatch):
    def serve(request):
        assert request.url.path == "/v1/memories:retrieve"
        assert request.headers["x-api-key"] == "test-key"
        body = json.loads(request.content)
        assert body["spaceKeys"] == [{"spaceId": SPACE}]
        assert body["fetchMemory"] and body["requestedSize"] == 2
        chunk = {
            **AUDIT,
            "memoryId": ID,
            "chunkId": ID,
            "chunkSequenceNumber": 0,
            "chunkText": FACT["content"],
            "vectorStatus": "COMPLETED",
        }
        records = [
            {"retrievedItem": {"chunk": {"chunk": chunk, "memoryIndex": 0, "resultSetId": ID, "relevanceScore": -0.8}}},
            {"memoryDefinition": memory()},
            {"status": {"code": "FEATURE_DISABLED", "message": "", "details": {"feature": "summarization"}}},
        ]
        return httpx.Response(200, text="\n".join(map(json.dumps, records)))

    backend = mock_server(monkeypatch, serve)
    result = backend.read_memory("semantic", {"search": "budget", "limit": 2})
    assert result["count"] == 1
    (item,) = result["items"]
    assert (item["key"], item["content"], item["metadata"]["source"]) == ("f004", FACT["content"], "profile")
    assert backend.read_memory("semantic", {"search": ""})["items"] == []


def test_write_waits_for_index_and_verifies_replayed_seed(monkeypatch):
    posts = 0

    def serve(request):
        nonlocal posts
        if request.url.path == "/v1/memories":
            posts += 1
            body = json.loads(request.content)
            assert body["memoryId"] == ID and body["metadata"] == {"mas_key": "f004", "source": "profile"}
            if posts == 1:
                return httpx.Response(201, json=memory("PENDING"))
            return httpx.Response(409, json={"error": "exists"})
        if request.url.path == "/v1/memories:batchGet":
            return httpx.Response(200, json={"results": [{"success": True, "memory": memory()}]})
        assert request.url.path == f"/v1/memories/{ID}" and request.url.params["include_content"].lower() == "true"
        return httpx.Response(
            200, json={**memory(), "originalContent": base64.b64encode(FACT["content"].encode()).decode()}
        )

    backend = mock_server(monkeypatch, serve)
    monkeypatch.setattr(goodmem, "sleep", lambda seconds: None)
    assert backend.write_many([FACT]) == ["f004"]
    assert backend.write_memory("semantic", FACT) == {"status": "ok", "key": "f004", "version": 1}
    with pytest.raises(ValueError, match="different content"):
        backend.write_memory("semantic", {**FACT, "content": "Changed"})


@pytest.mark.parametrize("source", [None, ""])
def test_write_serializes_objects_in_key_order_and_defaults_source(monkeypatch, source):
    def serve(request):
        body = json.loads(request.content)
        assert body["originalContent"] == '{"a": {"1": 1, "y": 2}, "b": 3}'
        assert body["metadata"] == {"mas_key": "f004", "source": "manual"}
        return httpx.Response(201, json=memory())

    backend = mock_server(monkeypatch, serve)
    content = {"b": 3, "a": {"y": 2, 1: 1}}
    assert backend.write_many([{**FACT, "content": content, "source": source}]) == ["f004"]


@pytest.mark.parametrize("stored_source", [None, ""])
def test_replay_of_older_json_seed(monkeypatch, stored_source):
    original = b'{"z": 2, "a": {"y": true, "x": 1}}'
    stored = {
        **memory(),
        "originalContent": base64.b64encode(original).decode(),
        "metadata": {"mas_key": "f004", "source": stored_source},
    }

    def serve(request):
        if request.method == "POST":
            return httpx.Response(409, json={"error": "exists"})
        return httpx.Response(200, json=stored)

    backend = mock_server(monkeypatch, serve)
    seed = {"key": "f004", "content": {"a": {"x": 1, "y": True}, "z": 2}}
    assert backend.write_many([seed]) == ["f004"]
    for change in (
        {"content": {"a": {"x": 1, "y": 1}, "z": 2}},
        {"content": json.dumps(seed["content"])},
        {"source": "profile"},
    ):
        with pytest.raises(ValueError, match="different content or metadata"):
            backend.write_many([{**seed, **change}])


def test_unsourced_seed_replays_the_old_loader_default(monkeypatch):
    seed = {"key": "f004", "content": "Daily budget: $200"}

    def serve(request):
        if request.method == "POST":
            return httpx.Response(409, json={"error": "exists"})
        stored = {
            **memory(),
            "metadata": {"mas_key": seed["key"], "source": seed["key"]},
            "originalContent": base64.b64encode(seed["content"].encode()).decode(),
        }
        return httpx.Response(200, json=stored)

    backend = mock_server(monkeypatch, serve)
    assert backend.write_many([seed]) == [seed["key"]]
    with pytest.raises(ValueError, match="different content or metadata"):
        backend.write_many([{**seed, "source": "manual"}])


@pytest.mark.parametrize("state", ["FAILED", "PENDING"])
def test_failed_and_timed_out_indexing(monkeypatch, state):
    backend = mock_server(monkeypatch, lambda request: httpx.Response(201, json=memory(state)))
    if state == "PENDING":
        times = iter([0, 121])
        monkeypatch.setattr(goodmem, "monotonic", lambda: next(times))
    with pytest.raises(TimeoutError if state == "PENDING" else RuntimeError):
        backend.write_memory("semantic", FACT)


def test_denied_and_incomplete_retrieval_do_not_return_empty_results(monkeypatch):
    backend = mock_server(monkeypatch, lambda request: httpx.Response(403, json={"error": "denied"}))
    with pytest.raises(PermissionDeniedError):
        backend.read_memory("semantic", {"search": "x"})
    backend = mock_server(
        monkeypatch,
        lambda request: httpx.Response(200, json={"status": {"code": "EMBEDDER_FAILED", "message": "unavailable"}}),
    )
    with pytest.raises(RuntimeError, match="EMBEDDER_FAILED"):
        backend.read_memory("semantic", {"search": "x"})


def test_explicit_space_and_secret_reference():
    layer = {"name": "semantic", "backend": "goodmem", "params": PARAMS}
    assert goodmem.goodmem_from_config({"types": [layer]}).space_id == UUID(SPACE)
    assert goodmem.goodmem_from_config({"enabled": False, "types": [layer]}) is None
    assert goodmem.goodmem_from_config("semantic") is None
    with pytest.raises(SecretRefError):
        goodmem.GoodMemMemoryProvider(**{**PARAMS, "api_key": "literal"})
    backend = goodmem.GoodMemMemoryProvider(**{**PARAMS, "url": "http://other.invalid"})
    with pytest.raises(SecretRefError):
        backend.read_memory("semantic", {"search": "x"})


def test_unnamed_write_uses_server_id(monkeypatch):
    def serve(request):
        body = json.loads(request.content)
        assert "memoryId" not in body and body["metadata"] == {"source": "manual"}
        assert body["originalContent"] == "An unkeyed note"
        return httpx.Response(201, json=memory())

    backend = mock_server(monkeypatch, serve)
    assert backend.write_memory("semantic", {"content": "An unkeyed note"})["key"] == ID


def test_index_status_failure(monkeypatch):
    def serve(request):
        if request.url.path == "/v1/memories":
            return httpx.Response(201, json=memory("PENDING"))
        return httpx.Response(200, json={"results": [{"success": False, "memoryId": ID}]})

    backend = mock_server(monkeypatch, serve)
    monkeypatch.setattr(goodmem, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match=ID):
        backend.write_many([FACT])


def test_unsupported_memory_type(monkeypatch):
    backend = mock_server(monkeypatch, lambda request: pytest.fail("unexpected HTTP request"))
    with pytest.raises(ValueError, match="semantic"):
        backend.read_memory("working", {"search": "x"})
    with pytest.raises(ValueError, match="semantic"):
        backend.write_memory("working", FACT)


def test_bulk_replay_reads_existing_seeds_in_one_request(monkeypatch):
    second_id = str(uuid5(UUID(SPACE), "f005"))
    second = {**FACT, "key": "f005"}
    content = base64.b64encode(FACT["content"].encode()).decode()
    requests = []

    def serve(request):
        requests.append(request.url.path)
        assert json.loads(request.content)["includeContent"] is True
        return httpx.Response(
            200,
            json={
                "results": [
                    {"success": True, "memory": {**memory(), "originalContent": content}},
                    {
                        "success": True,
                        "memory": {
                            **memory(),
                            "originalContent": content,
                            "memoryId": second_id,
                            "metadata": {"source": "profile", "mas_key": "f005"},
                        },
                    },
                ]
            },
        )

    backend = mock_server(monkeypatch, serve)
    assert backend.write_many([FACT, second]) == ["f004", "f005"]
    assert requests == ["/v1/memories:batchGet"]


def test_bulk_seed_read_denial_is_propagated(monkeypatch):
    def serve(request):
        assert request.url.path == "/v1/memories:batchGet"
        return httpx.Response(
            200,
            json={
                "results": [{"success": False, "memoryId": ID, "error": {"code": 7, "message": "permission denied"}}]
            },
        )

    backend = mock_server(monkeypatch, serve)
    with pytest.raises(RuntimeError, match=ID):
        backend.write_many([FACT, {**FACT, "key": "f005"}])
