#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The requests ``agntcy-dir`` builds, checked against the real ``agntcy-dir`` message types. Runs only when the SDK
imports. A stub stands in for the gRPC stubs: nothing connects to any server."""

from __future__ import annotations

import pytest

pytest.importorskip("agntcy.dir_sdk.client")

from agntcy.dir_sdk.client import Config  # noqa: E402
from agntcy.dir_sdk.models import core_v1, search_v1  # noqa: E402
from google.protobuf import json_format, struct_pb2  # noqa: E402
from library_ioa.plugins.directory.agntcy_dir import AgntcyDir, SdkBackend  # noqa: E402
from mas.ctl.directory import DirectoryError  # noqa: E402

CID = "baeareiabcdefghijklmnopqrstuvwxyz234567"
RECORD = {"name": "chair", "version": "1", "authors": ["me"], "skills": [{"name": "a/b", "id": 10201}]}


class Rpc(Exception):
    def __init__(self, name):
        self._name = name

    def code(self):
        return type("Code", (), {"name": self._name})()


class Stub:
    """Records the request and the deadline of each call and answers like the Directory."""

    def __init__(self, answer=()):
        self.calls, self.answer, self.error = [], list(answer), None

    def __call__(self, request, timeout=None, metadata=None):
        self.calls.append((list(request) if hasattr(request, "__next__") else request, timeout))
        if self.error:
            raise self.error
        return iter(self.answer)


class Client:
    def __init__(self, **stubs):
        self.search_client = type("S", (), {"SearchCIDs": stubs.get("cids", Stub())})()
        self.store_client = type(
            "T",
            (),
            {
                "Push": stubs.get("push", Stub()),
                "Pull": stubs.get("pull", Stub()),
                "Delete": stubs.get("delete", Stub()),
            },
        )()


def backend(**stubs):
    return SdkBackend({}, 7.0, client=Client(**stubs))


def test_search_builds_one_query_per_field_and_a_deadline():
    stub = Stub([search_v1.SearchCIDsResponse(record_cid=CID)])
    got = backend(cids=stub).cids(
        [("name", "chair*"), ("version", "1"), ("author", "me"), ("skill", "a/b"), ("domain", "c/d")], 25
    )
    assert got == [CID]
    ((request, timeout),) = stub.calls
    assert timeout == 7.0 and isinstance(request, search_v1.SearchCIDsRequest) and request.limit == 25
    assert [(q.type, q.value) for q in request.queries] == [
        (search_v1.RECORD_QUERY_TYPE_NAME, "chair*"),
        (search_v1.RECORD_QUERY_TYPE_VERSION, "1"),
        (search_v1.RECORD_QUERY_TYPE_AUTHOR, "me"),
        (search_v1.RECORD_QUERY_TYPE_SKILL_NAME, "a/b"),
        (search_v1.RECORD_QUERY_TYPE_DOMAIN_NAME, "c/d"),
    ]


def test_pull_asks_for_the_cids_in_order_and_gives_plain_records_with_integers():
    data = json_format.ParseDict(RECORD, struct_pb2.Struct())
    stub = Stub([core_v1.Record(data=data)])
    (record,) = backend(pull=stub).pull([CID])
    refs, timeout = stub.calls[0]
    assert [r.cid for r in refs] == [CID] and timeout == 7.0
    assert record == RECORD and isinstance(record["skills"][0]["id"], int)


def test_push_sends_the_record_as_a_struct_and_returns_the_cid():
    stub = Stub([core_v1.RecordRef(cid=CID)])
    assert backend(push=stub).push(RECORD) == CID
    (sent,), timeout = stub.calls[0]
    assert isinstance(sent, core_v1.Record) and timeout == 7.0
    assert json_format.MessageToDict(sent.data)["name"] == "chair"
    with pytest.raises(DirectoryError, match="no id"):
        backend(push=Stub([])).push(RECORD)


def test_delete_sends_the_ref_and_not_found_is_not_an_error():
    stub = Stub()
    backend(delete=stub).delete(CID)
    (ref,), timeout = stub.calls[0]
    assert ref == core_v1.RecordRef(cid=CID) and timeout == 7.0
    gone = Stub()
    gone.error = Rpc("NOT_FOUND")
    backend(delete=gone).delete(CID)
    down = Stub()
    down.error = Rpc("UNAVAILABLE")
    with pytest.raises(Rpc):
        backend(delete=down).delete(CID)


def test_the_plugin_through_the_real_messages_end_to_end():
    data = json_format.ParseDict(RECORD, struct_pb2.Struct())
    client = Client(
        cids=Stub([search_v1.SearchCIDsResponse(record_cid=CID)]),
        pull=Stub([core_v1.Record(data=data)]),
        push=Stub([core_v1.RecordRef(cid=CID)]),
    )
    directory = AgntcyDir({}, lambda ref: "", client_factory=lambda s, t: SdkBackend(s, t, client=client))
    assert directory.publish(RECORD) == CID
    (found,) = directory.search({"name": "chair"})
    assert found["id"] == CID and found["skills"] == RECORD["skills"]


def test_the_settings_the_plugin_builds_are_accepted_by_the_real_config():
    seen = []
    plugin = AgntcyDir(
        {"server_address": "dir:443", "tls_skip_verify": True},
        lambda ref: "",
        client_factory=lambda s, t: seen.append(s) or Client(),
    )
    plugin._settings()  # noqa: SLF001
    config = Config(**plugin._settings())  # noqa: SLF001
    assert config.server_address == "dir:443" and config.tls_skip_verify is True and config.auth_mode == ""
    assert config.spiffe_svid_timeout == 30.0


def test_a_real_client_is_built_without_connecting():
    plugin = AgntcyDir({"server_address": "127.0.0.1:1"}, lambda ref: "")
    with pytest.raises(DirectoryError, match="unavailable|timed out"):
        plugin.search({"name": "x"})  # a closed port: the call fails fast, nothing answers
