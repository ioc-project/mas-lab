#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Connection resolution, the ClickHouse query and argument checks of the OTel codecs."""

from __future__ import annotations

import urllib.parse

import pytest
from fake_clickhouse import FakeClickHouse
from mas.lab.infra.datastore import DatastoreSpec
from mas.library.lab.codecs import otel_codecs as oc
from mas.library.telemetry.clickhouse_http import clickhouse_url
from secret_fakes import bound_secrets


def test_password_comes_from_the_secret_store() -> None:
    store = DatastoreSpec(
        host="ch.example", port=8123, password={"secret": "clickhouse"}, uri="http://ch.example:8123/"
    )
    with bound_secrets({"clickhouse": "secret"}):
        conn = oc._resolve_ch_conn(store)
    assert conn["password"] == "secret"
    assert clickhouse_url(conn) == "http://ch.example:8123"
    from mas.runtime.secrets.errors import SecretMissing

    assert oc._resolve_ch_conn(DatastoreSpec(host="ch.example", port=8123))["password"] == ""
    with pytest.raises(SecretMissing):  # a configured ref is required
        oc._resolve_ch_conn(DatastoreSpec(host="ch.example", port=8123, password={"secret": "clickhouse"}))


def test_decode_sends_the_store_password_and_filters_by_the_session_attribute() -> None:
    with FakeClickHouse() as server:
        with bound_secrets({"clickhouse": "CH-CANARY"}):
            store = DatastoreSpec(uri=server.url, user="u", database="db", password={"secret": "clickhouse"})
            assert oc.ClickHouseOtelCodec(store).decode(session_id="s1") == []
    assert server.requests[0]["credentials"] == "u:CH-CANARY"
    assert "mas.session.id" in urllib.parse.unquote_plus(server.requests[0]["path"])


def test_nothing_declared_means_no_password_even_for_a_loopback_server() -> None:
    # kills: an implicit default secret ``clickhouse`` sent to a server that declared none
    with bound_secrets({"clickhouse": "CH-CANARY"}):
        assert oc._resolve_ch_conn(DatastoreSpec(host="localhost", port=8123))["password"] == ""


def test_connection_data_does_not_reveal_the_connections_password() -> None:
    # kills: the codec failing because connections.yaml names a required password it never uses
    from mas.lab.connections import bind_user_connections, reset_user_connections

    token = bind_user_connections({"connections": {"clickhouse": {"password": {"secret": "absent"}}}})
    try:
        with bound_secrets({}):
            conn = oc._resolve_ch_conn(DatastoreSpec(host="ch.example", port=8123))
    finally:
        reset_user_connections(token)
    assert (conn["host"], conn["port"], conn["password"]) == ("ch.example", 8123, "")


def test_clickhouse_decode_needs_an_id() -> None:
    codec = oc.ClickHouseOtelCodec(DatastoreSpec(host="ch.example", port=8123))
    with pytest.raises(ValueError, match="provide session_id, run_id, or trace_id"):
        codec.decode(by="trace", table="spans", app_name="app")


@pytest.mark.parametrize(
    "codec",
    [oc.OtlpOtelCodec, oc.FilesystemOtelCodec, oc.FilesystemEventsCodec],
)
def test_encode_refuses_an_unknown_artifact(codec, tmp_path) -> None:
    with pytest.raises(TypeError, match="expected list"):
        codec(DatastoreSpec(path=str(tmp_path))).encode(42)


@pytest.mark.parametrize("cls", [oc.FilesystemOtelCodec, oc.FilesystemEventsCodec])
def test_filesystem_codec_stays_in_its_store_and_keeps_the_earlier_file(cls, tmp_path) -> None:
    store = tmp_path / "store"
    codec = cls(DatastoreSpec(type="filesystem", path=str(store)))
    codec.encode([{"a": 1}], filename="x.jsonl")
    for name in ("../escape.jsonl", str(tmp_path / "abs.jsonl"), "sub/../../e.jsonl"):
        with pytest.raises(ValueError):
            codec.encode([{"a": 2}], filename=name)
    assert not (tmp_path / "escape.jsonl").exists() and not (tmp_path / "abs.jsonl").exists()
    with pytest.raises(TypeError):
        codec.encode([{"bad": object()}], filename="x.jsonl")
    assert codec.decode(filename="x.jsonl") == [{"a": 1}]
    assert [p.name for p in store.iterdir()] == ["x.jsonl"]


def _one_span() -> list[dict]:
    return [
        {
            "name": "s",
            "context": {"trace_id": "0x" + "1" * 32, "span_id": "0x" + "2" * 16, "trace_state": "[]"},
            "kind": "SpanKind.INTERNAL",
            "parent_id": None,
            "start_time": "2026-01-01T00:00:00.000000Z",
            "end_time": "2026-01-01T00:00:01.000000Z",
            "status": {"status_code": "OK"},
            "attributes": {"application_id": "app", "session.id": "s1"},
            "events": [],
            "links": [],
            "resource": {"attributes": {"service.name": "app"}, "schema_url": ""},
        }
    ]


def test_otlp_push_refused_or_unreachable_is_an_error_not_a_success(monkeypatch) -> None:
    from mas.library.telemetry.collector import otlp

    codec = oc.OtlpOtelCodec(DatastoreSpec(type="otlp", uri="http://127.0.0.1:9"))
    for failure in ("HTTP 500: boom", "Connection refused"):
        monkeypatch.setattr(otlp, "_http_post_json", lambda url, payload, f=failure: f)
        with pytest.raises(RuntimeError, match="did not take the spans"):
            codec.encode(_one_span())
    monkeypatch.setattr(otlp, "_http_post_json", lambda url, payload: None)
    codec.encode(_one_span())


@pytest.mark.parametrize("filename", ["", None, 3, "bad\x00name", "../out.jsonl", "/etc/passwd", "."])
def test_a_filename_outside_the_store_is_refused(tmp_path, filename) -> None:
    # kills: a filename that climbs out of the store, is absolute, empty or not a name being written or read
    with pytest.raises(ValueError):
        oc._inside(tmp_path, filename)


def test_a_filename_inside_the_store_resolves_under_it(tmp_path) -> None:
    # kills: a plain or nested name refused
    assert oc._inside(tmp_path, "spans.jsonl") == (tmp_path / "spans.jsonl").resolve()
    assert oc._inside(tmp_path, "sub/spans.jsonl") == (tmp_path / "sub" / "spans.jsonl").resolve()


def test_an_atomic_write_stores_a_list_and_copies_a_file(tmp_path) -> None:
    # kills: a list not written as one json object per line, a file not copied
    out = tmp_path / "deep" / "spans.jsonl"
    oc._write_jsonl_atomic(out, [{"a": 1}, {"b": 2}])
    assert out.read_text().splitlines() == ['{"a": 1}', '{"b": 2}']
    source = tmp_path / "src.jsonl"
    source.write_text('{"c": 3}\n')
    oc._write_jsonl_atomic(out, source)
    assert out.read_text() == '{"c": 3}\n'
    assert [p.name for p in out.parent.iterdir()] == ["spans.jsonl"]


def test_a_refused_or_failed_write_leaves_the_earlier_file_and_no_temp_file(tmp_path) -> None:
    # kills: a bad artifact truncating the earlier file, a failed copy leaving a temp file behind
    out = tmp_path / "spans.jsonl"
    out.write_text("old\n")
    with pytest.raises(TypeError):
        oc._write_jsonl_atomic(out, 42)
    with pytest.raises(FileNotFoundError):
        oc._write_jsonl_atomic(out, tmp_path / "missing.jsonl")
    assert out.read_text() == "old\n"
    assert [p.name for p in tmp_path.iterdir()] == ["spans.jsonl"]
