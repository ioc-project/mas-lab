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
from mas.library.memory_goodmem import goodmem
from mas.runtime.secrets import SecretResolver, set_process_resolver
from mas.runtime.secrets.errors import SecretRefError
from secret_fakes import MemorySecretStore

SPACE = "02922ba9-2708-48f4-8762-559f88442f1c"
URL = "https://goodmem.example"
PARAMS = {"url": URL, "space_id": SPACE, "api_key": {"secret": "goodmem"}}
FACT = {"key": "f004", "content": "Daily budget: $200", "source": "profile"}
ID = str(uuid5(UUID(SPACE), json.dumps(["", "", "f004"])))
AUDIT = {"createdAt": 1, "updatedAt": 1, "createdById": ID, "updatedById": ID}


def plain(metadata: dict) -> dict:
    """The metadata a write sends, without ``mas_metadata``: that field is the rest as JSON text, and says so here."""
    rest = {k: v for k, v in metadata.items() if k != "mas_metadata"}
    assert json.loads(metadata["mas_metadata"]) == rest
    return rest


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
        assert body["fetchMemory"] and body["requestedSize"] == 3  # one more than the limit, to set has_more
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
            assert body["memoryId"] == ID and plain(body["metadata"]) == {"mas_key": "f004", "source": "profile"}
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
        backend.write_many([{**FACT, "content": "Changed"}])


@pytest.mark.parametrize("source", [None, ""])
def test_write_serializes_objects_in_key_order_and_defaults_source(monkeypatch, source):
    def serve(request):
        body = json.loads(request.content)
        assert body["originalContent"] == '{"a": {"1": 1, "y": 2}, "b": 3}'
        assert plain(body["metadata"]) == {"mas_key": "f004", "source": "manual"}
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
    assert goodmem.GoodMemMemoryProvider(**PARAMS).space_id == UUID(SPACE)
    with pytest.raises(SecretRefError):
        goodmem.GoodMemMemoryProvider(**{**PARAMS, "api_key": "literal"})
    backend = goodmem.GoodMemMemoryProvider(**{**PARAMS, "url": "http://other.invalid"})
    with pytest.raises(SecretRefError):
        backend.read_memory("semantic", {"search": "x"})


def test_unnamed_write_uses_server_id(monkeypatch):
    def serve(request):
        body = json.loads(request.content)
        assert "memoryId" not in body and plain(body["metadata"]) == {"source": "manual"}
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
    second_id = str(uuid5(UUID(SPACE), json.dumps(["", "", "f005"])))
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


def binding(url="goodmem://localhost:8080", **row):
    from mas.runtime.contracts.memory_contract import MemoryBinding
    from mas.runtime.secrets.ref import SecretRef

    params = {"space_id": SPACE, **row.pop("params", {})}
    return MemoryBinding(name="facts", agent_id="a", url=url, secret=SecretRef(name="goodmem"), params=params, **row)


def test_from_binding_reads_the_address_space_and_secret():
    backend = goodmem.GoodMemMemoryProvider.from_binding(binding())
    assert (backend.url, backend.space_id) == ("http://localhost:8080", UUID(SPACE))
    assert (
        goodmem.GoodMemMemoryProvider.from_binding(binding("goodmems://gm.example.com")).url == "https://gm.example.com"
    )


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ({"url": "goodmem://"}, "goodmem://HOST"),
        ({"params": {"space_id": ""}}, "space_id"),
        ({"params": {"colour": "red"}}, "unknown GoodMem field"),
        ({"secret": None}, "needs a secret"),
    ],
)
def test_from_binding_refuses_an_incomplete_row(row, message):
    b = binding(**{k: v for k, v in row.items() if k == "params"})
    b = type(b)(**{**b.__dict__, **{k: v for k, v in row.items() if k != "params"}})
    with pytest.raises(ValueError, match=message):
        goodmem.GoodMemMemoryProvider.from_binding(b)


def test_the_bound_provider_searches_with_the_bound_secret(monkeypatch):
    seen = {}

    def serve(request):
        seen["key"] = request.headers["x-api-key"]
        return httpx.Response(
            200,
            text=json.dumps(
                {"status": {"code": "FEATURE_DISABLED", "message": "", "details": {"feature": "summarization"}}}
            ),
        )

    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": "bound-key"}})))
    monkeypatch.setattr(goodmem, "httpx_client_kwargs_for", lambda url: {"transport": httpx.MockTransport(serve)})
    backend = goodmem.GoodMemMemoryProvider.from_binding(binding())
    assert backend.read_memory("semantic", {"search": "budget"})["count"] == 0
    assert seen["key"] == "bound-key"


def test_a_rewrite_replaces_the_memory_and_moves_the_version_on(monkeypatch):
    calls = []
    stored = {**memory(), "originalContent": base64.b64encode(FACT["content"].encode()).decode()}

    def serve(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            if any(m == "DELETE" for m, _ in calls):
                body = json.loads(request.content)
                assert plain(body["metadata"]) == {"mas_key": "f004", "source": "profile", "mas_version": 2}
                return httpx.Response(201, json={**memory(), "metadata": {**memory()["metadata"], "mas_version": 2}})
            return httpx.Response(409, json={"error": "exists"})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json=stored)

    backend = mock_server(monkeypatch, serve)
    receipt = backend.write_memory("semantic", {**FACT, "content": "Daily budget: $300"})
    assert receipt == {"status": "ok", "key": "f004", "version": 2}
    assert ("DELETE", f"/v1/memories/{ID}") in calls


@pytest.mark.parametrize(
    ("url", "ca_file"),
    [("goodmem://localhost:8080", "/tmp/ca.pem"), ("goodmems://localhost:8080", ""), ("goodmems://localhost:8080", 7)],
)
def test_ca_file_is_a_path_for_an_https_address_only(url, ca_file):
    b = binding(url, params={"ca_file": ca_file})
    with pytest.raises(ValueError, match="ca_file"):
        goodmem.GoodMemMemoryProvider.from_binding(b)


def test_a_service_with_its_own_certificate_is_verified_against_ca_file(tmp_path):
    """A real HTTPS server with a self-signed certificate: refused without ca_file, served with it. Never unverified."""
    import http.server
    import shutil
    import ssl
    import subprocess
    import threading

    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )  # fmt: skip
    body = json.dumps({"status": {"code": "FEATURE_DISABLED", "message": "", "details": {"feature": "summarization"}}})

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": "k"}})))
    try:
        url = f"goodmems://localhost:{server.server_port}"
        plain = goodmem.GoodMemMemoryProvider.from_binding(binding(url))
        with pytest.raises(Exception, match="(?i)certificate|ssl|connect"):
            plain.read_memory("semantic", {"search": "x"})
        pinned = goodmem.GoodMemMemoryProvider.from_binding(binding(url, params={"ca_file": str(cert)}))
        assert pinned.read_memory("semantic", {"search": "x"})["count"] == 0
    finally:
        server.shutdown()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://localhost:8080", "http://localhost:8080"),
        ("https://gm.example.com", "https://gm.example.com"),
        ("goodmem://localhost:8080", "http://localhost:8080"),
        ("goodmems://gm.example.com", "https://gm.example.com"),
    ],
)
def test_an_http_address_and_the_short_forms_reach_the_same_service(url, expected):
    assert goodmem.GoodMemMemoryProvider.from_binding(binding(url)).url == expected


def test_only_an_https_address_takes_a_ca_file_and_other_schemes_are_refused():
    ok = goodmem.GoodMemMemoryProvider.from_binding(binding("https://gm.example.com", params={"ca_file": "/x/ca.pem"}))
    assert ok.ca_file == "/x/ca.pem"
    with pytest.raises(ValueError, match="ca_file"):
        goodmem.GoodMemMemoryProvider.from_binding(binding("http://gm.example.com", params={"ca_file": "/x/ca.pem"}))
    with pytest.raises(ValueError, match="http"):
        goodmem.GoodMemMemoryProvider.from_binding(binding("ftp://gm.example.com"))


def test_delete_removes_the_memory_of_this_agent_and_name(monkeypatch):
    calls = []
    mine = {"mas_key": "f004", "source": "profile", "mas_agent": "a1", "mas_memory": "facts"}
    memory_id = str(uuid5(UUID(SPACE), json.dumps(["a1", "facts", "f004"])))

    def serve(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={**memory(), "memoryId": memory_id, "metadata": mine})
        return httpx.Response(204)

    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": "test-key"}})))
    monkeypatch.setattr(goodmem, "httpx_client_kwargs_for", lambda url: {"transport": httpx.MockTransport(serve)})
    backend = goodmem.GoodMemMemoryProvider(**PARAMS, agent_id="a1", name="facts")
    assert backend.delete_memory("semantic", "f004") == {"status": "ok", "key": "f004", "deleted": True}
    assert ("DELETE", f"/v1/memories/{memory_id}") in calls


def test_delete_of_a_missing_key_is_not_an_error(monkeypatch):
    def serve(request):
        return httpx.Response(404, json={"error": "not found"})

    backend = mock_server(monkeypatch, serve)
    assert backend.delete_memory("semantic", "nope") == {"status": "ok", "key": "nope", "deleted": False}


def test_delete_never_removes_a_memory_of_another_agent_found_by_its_uuid(monkeypatch):
    calls = []
    theirs = {"mas_agent": "someone-else", "mas_memory": "facts"}

    def serve(request):
        calls.append(request.method)
        return httpx.Response(200, json={**memory(), "metadata": theirs})

    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": "test-key"}})))
    monkeypatch.setattr(goodmem, "httpx_client_kwargs_for", lambda url: {"transport": httpx.MockTransport(serve)})
    backend = goodmem.GoodMemMemoryProvider(**PARAMS, agent_id="a1", name="facts")
    assert backend.delete_memory("semantic", ID)["deleted"] is False
    assert "DELETE" not in calls


def test_delete_never_removes_a_memory_of_another_space(monkeypatch):
    calls = []

    def serve(request):
        calls.append(request.method)
        return httpx.Response(200, json={**memory(), "spaceId": "11111111-1111-1111-1111-111111111111"})

    backend = mock_server(monkeypatch, serve)
    assert backend.delete_memory("semantic", "f004")["deleted"] is False
    assert "DELETE" not in calls
