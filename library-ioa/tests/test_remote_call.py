#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""remote_call: the wire, the layer, the transports, and the ``remote-hook`` plugin against fake remotes."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from library_ioa.plugins.remote_call import (
    RemoteCallLayer,
    RemoteError,
    register_local,
    transport_for,
    unregister_local,
    wire,
)
from library_ioa.plugins.remote_call import (
    hook as hook_module,
)
from library_ioa.plugins.remote_call.hook import RemoteHook
from library_ioa.plugins.remote_call.transports import HttpTransport, LocalTransport
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.hooks import Binding, HookContext, HookError, RunBinding, lifecycle_session
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.registry import register_plugin, unregister_plugin
from mas.runtime.secrets import SecretRef
from mas.testkit.contracts.lifecycle_hook import LifecycleHookConformance, LifecycleHookSubject, run_invariants

# -- the wire -----------------------------------------------------------------------------------------------------


def _req(**over: Any) -> dict[str, Any]:
    return {**wire.request("c", "m", {"a": 1}, deadline=10.5, id="r1"), **over}


def test_a_request_and_an_answer_round_trip() -> None:
    assert wire.parse_request(wire.encode(_req())) == _req()
    ok = wire.answer("r1", result={"x": 1})
    assert wire.parse_answer(wire.encode(ok), expect_id="r1")["result"] == {"x": 1}
    assert wire.parse_answer(wire.encode(wire.answer("r1")), expect_id="r1") == {"v": 1, "id": "r1", "ok": True}
    refused = wire.parse_answer(wire.encode(wire.answer("r1", error=("no", "because"))), expect_id="r1")
    assert refused["ok"] is False and refused["error"] == {"code": "no", "message": "because"}
    assert wire.new_id() != wire.new_id()


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b'{"v":1,"v":1,"id":"a","ok":true}',  # repeated key
        b'{"v":1,"id":"a","ok":true,"extra":1}',  # unknown key
        b'{"v":2,"id":"a","ok":true}',
        b'{"v":true,"id":"a","ok":true}',
        b'{"v":1,"id":"a b","ok":true}',
        b'{"v":1,"id":"a","ok":"yes"}',
        b'{"v":1,"id":"a","ok":true,"error":{}}',
        b'{"v":1,"id":"a","ok":false}',
        b'{"v":1,"id":"a","ok":false,"result":1,"error":{"code":"c","message":"m"}}',
        b'{"v":1,"id":"a","ok":false,"error":{"code":"c"}}',
        b'{"v":1,"id":"a","ok":false,"error":{"code":1,"message":"m"}}',
        b'{"v":1,"id":"a","ok":true,"result":NaN}',
        b"\xff\xfe",
        b'{"v":1,"id":"b","ok":true}',  # an answer for another request
    ],
)
def test_an_answer_that_is_not_strictly_ours_is_refused(raw: bytes) -> None:
    with pytest.raises(wire.WireError):
        wire.parse_answer(raw, expect_id="a")


@pytest.mark.parametrize(
    "change",
    [{"contract": "bad name"}, {"method": 5}, {"params": []}, {"deadline": "soon"}, {"deadline": True}],
)
def test_a_request_with_a_wrong_field_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(wire.WireError):
        wire.parse_request(json.dumps(_req(**change)))


def test_a_request_must_have_every_field_and_a_bounded_size() -> None:
    with pytest.raises(wire.WireError, match="a request has"):
        wire.parse_request(json.dumps({"v": 1, "id": "a", "contract": "c"}))
    with pytest.raises(wire.WireError, match="byte limit"):
        wire.encode({"big": "x" * 100}, max_bytes=50)
    with pytest.raises(wire.WireError, match="byte limit"):
        wire.parse_answer("x" * 100, expect_id="a", max_bytes=50)
    with pytest.raises(wire.WireError):
        wire.request("c", "m", {}, deadline=float("nan"))


def test_a_refusal_names_a_key_cut_short_and_never_quotes_a_value() -> None:
    with pytest.raises(wire.WireError) as raised:
        wire.parse_answer(b'{"v":1,"id":"a","ok":true,"' + b"k" * 80 + b'":1}', expect_id="a")
    assert "k" * 40 not in str(raised.value)


# -- the layer over a local remote ----------------------------------------------------------------------------------


class Remote:
    """A fake remote: ``mode`` says how it answers; every request it sees is kept."""

    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.seen: list[dict[str, Any]] = []

    async def __call__(self, data: bytes) -> Any:
        req = wire.parse_request(data)
        self.seen.append(req)
        if self.mode == "refuse" and req["method"] == "prepare":
            return wire.encode(wire.answer(req["id"], error=("no", "not now")))
        if self.mode == "refuse-commit" and req["method"] == "commit":
            return wire.encode(wire.answer(req["id"], error=("no", "late")))
        if self.mode == "hang":
            await asyncio.sleep(30)
        if self.mode == "crash":
            raise RuntimeError("the remote crashed")
        if self.mode == "wrong-id":
            return wire.encode(wire.answer("someone-else"))
        if self.mode == "noise-then-answer":
            return [b"garbage", wire.encode(wire.answer("other")), wire.encode(wire.answer(req["id"], result=7))]
        if self.mode == "noise-only":
            return [b"garbage"] * 40
        if self.mode == "nothing":
            return []
        return wire.encode(wire.answer(req["id"], result=len(self.seen)))


@pytest.fixture
def remote():
    made: list[str] = []

    def make(mode: str = "ok", name: str = "fake") -> Remote:
        fake = Remote(mode)
        register_local(name, fake)
        made.append(name)
        return fake

    yield make
    for name in made:
        unregister_local(name)


def _layer(url: str = "local://fake", **kw: Any) -> RemoteCallLayer:
    return RemoteCallLayer.wrap(transport_for(url, **kw))


async def test_a_call_sends_one_request_with_a_deadline_and_returns_the_result(remote: Callable) -> None:
    fake = remote()
    assert await _layer().acall("lifecycle_hook", "prepare", {"k": "v"}, timeout=5) == 1
    (req,) = fake.seen
    assert (req["contract"], req["method"], req["params"], req["v"]) == ("lifecycle_hook", "prepare", {"k": "v"}, 1)
    assert isinstance(req["deadline"], float) and req["deadline"] > 0


async def test_a_refusal_is_a_remote_error_with_the_remotes_code(remote: Callable) -> None:
    remote("refuse")
    with pytest.raises(RemoteError) as raised:
        await _layer().acall("c", "prepare", {}, timeout=5)
    assert raised.value.code == "no" and "not now" not in str(raised.value)


async def test_no_answer_by_the_deadline_is_a_timeout_and_the_request_is_sent_once(remote: Callable) -> None:
    fake = remote("hang")
    with pytest.raises(TimeoutError):
        await _layer().acall("c", "m", {}, timeout=0.05)
    assert len(fake.seen) == 1


async def test_a_crash_of_the_remote_reaches_the_caller(remote: Callable) -> None:
    remote("crash")
    with pytest.raises(RuntimeError, match="crashed"):
        await _layer().acall("c", "m", {}, timeout=5)


@pytest.mark.parametrize("mode", ["wrong-id", "nothing"])
async def test_an_answer_for_another_id_is_ignored_and_none_for_ours_is_a_timeout(remote: Callable, mode: str) -> None:
    fake = remote(mode)
    with pytest.raises(TimeoutError):
        await _layer().acall("c", "m", {}, timeout=5)
    assert len(fake.seen) == 1


async def test_documents_that_are_not_the_answer_are_skipped_up_to_a_bound(remote: Callable) -> None:
    remote("noise-then-answer")
    assert await _layer().acall("c", "m", {}, timeout=5) == 7
    remote("noise-only", name="noisy")
    with pytest.raises(AgentCommError, match="too many documents"):
        await _layer("local://noisy").acall("c", "m", {}, timeout=5)


async def test_without_wait_the_request_is_sent_and_nothing_is_read(remote: Callable) -> None:
    fake = remote("wrong-id")
    assert await _layer().acall("c", "notify", {}, timeout=5, wait=False) is None
    remote("nothing", name="empty")
    assert await _layer("local://empty").acall("c", "notify", {}, timeout=5, wait=False) is None
    assert len(fake.seen) == 1
    with pytest.raises(AgentCommError, match="no local remote named 'gone'"):
        await _layer("local://gone").acall("c", "notify", {}, timeout=5, wait=False)


async def test_a_document_over_the_bound_is_refused_and_the_bound_is_a_parameter(remote: Callable) -> None:
    remote()
    layer = RemoteCallLayer.wrap(transport_for("local://fake"), {"max_bytes": 200})
    assert layer.max_bytes == 200
    with pytest.raises(wire.WireError, match="byte limit"):
        await layer.acall("c", "m", {"big": "x" * 300}, timeout=5)
    assert RemoteCallLayer.wrap(transport_for("local://fake")).max_bytes == wire.MAX_BYTES


def test_the_layer_needs_a_remote_call_transport_below_it() -> None:
    with pytest.raises(AgentCommError, match="needs a remote call transport"):
        RemoteCallLayer.wrap(object())


# -- the transports -----------------------------------------------------------------------------------------------


def test_the_scheme_of_the_url_picks_the_transport() -> None:
    assert isinstance(transport_for("local://x"), LocalTransport)
    http = transport_for("http://127.0.0.1:1/rpc", headers={"x-a": "1"}, timeout=3)
    assert isinstance(http, HttpTransport)
    http.stop()
    for bad in ("", "local://", "ftp://h/x", "slim://org/ns/name", "no-scheme"):
        with pytest.raises(AgentCommError, match="a remote call url is"):
            transport_for(bad)


def test_http_needs_the_http_layer_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime import registry

    monkeypatch.setattr(registry.get_registry(), "resolve_by_type", lambda *_a, **_k: None)
    with pytest.raises(AgentCommError, match="http layer plugin is not installed"):
        transport_for("http://127.0.0.1:1/x")


def test_a_local_name_is_taken_once_and_echo_is_built_in() -> None:
    register_local("twice", Remote())
    try:
        with pytest.raises(AgentCommError, match="already registered"):
            register_local("twice", Remote())
    finally:
        unregister_local("twice")
    unregister_local("twice")  # unknown: nothing
    assert asyncio.run(_layer("local://echo").acall("c", "m", {}, timeout=5)) is None


def test_http_posts_one_request_and_the_body_is_the_answer() -> None:
    seen: list[tuple[dict[str, Any], dict[str, str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            req = wire.parse_request(body)
            seen.append((req, {k.lower(): v for k, v in self.headers.items()}))
            out = wire.encode(wire.answer(req["id"], result="http-ok"))
            self.send_response(503 if req["method"] == "down" else 200)
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/hook"

    async def run() -> None:
        layer = _layer(url, headers={"x-static": "1"}, timeout=5)
        assert await layer.acall("c", "m", {"p": 1}, timeout=5) == "http-ok"
        with pytest.raises(AgentCommError, match="503"):
            await layer.acall("c", "down", {}, timeout=5)
        layer.stop()

    try:
        asyncio.run(run())
    finally:
        server.shutdown()
        server.server_close()
    assert seen[0][0]["params"] == {"p": 1} and seen[0][1]["x-static"] == "1"


# -- the remote-hook plugin -------------------------------------------------------------------------------------------


def _ctx(event: str, params: dict[str, Any], *, blocking: bool = True, agent: str | None = "a") -> HookContext:
    run = RunBinding(name="mas", version="1", description="d", entry_agent="a")
    binding = Binding(agent_id=agent, name="mas", a2a_url="http://127.0.0.1:1", card={"name": "a"}) if agent else None
    return HookContext(
        event=event,
        hook_id="h",
        params=params,
        run=run,
        binding=binding,
        infra=ResolvedInfra(),
        reveal=lambda ref: "tok-" + ref.name,
        host_env={},
        blocking=blocking,
    )


def _methods(fake: Remote) -> list[str]:
    return [r["method"] for r in fake.seen]


def test_check_reads_the_url_and_never_shows_its_query() -> None:
    hook = RemoteHook()
    assert hook.check(None, {"url": "local://x"}) == [] and hook.check(None, {"url": "https://h/x"}) == []
    (problem,) = hook.check(None, {"url": "ftp://h/x?token=zzz"})
    assert "ftp://h/x" in problem and "zzz" not in problem


def test_a_blocking_open_is_prepare_then_commit_with_one_txn_and_a_deadline(remote: Callable) -> None:
    fake = remote()
    hook = RemoteHook()
    ctx = _ctx("agent.opened", {"url": "local://fake", "timeout": 5})
    hook.on("agent.opened", ctx)
    hook.commit("agent.opened", ctx)
    assert _methods(fake) == ["prepare", "commit"]
    prepare, commit = fake.seen
    assert prepare["params"]["txn"] and prepare["params"]["txn"] == commit["params"]["txn"]
    assert prepare["params"]["agent"]["agent_id"] == "a" and prepare["params"]["run"]["name"] == "mas"
    assert prepare["params"]["event"] == "agent.opened" and prepare["contract"] == "lifecycle_hook"
    assert prepare["deadline"] > 0 and commit["deadline"] >= prepare["deadline"]
    hook.abort("agent.opened", ctx)  # no prepare is waiting: it still tells the remote, with no txn
    assert fake.seen[-1]["method"] == "abort" and fake.seen[-1]["params"]["txn"] == ""


def test_every_other_case_is_a_notify_whose_answer_is_ignored(remote: Callable) -> None:
    fake = remote("wrong-id")  # an answer, and one for nobody: either way nothing is read
    hook = RemoteHook()
    params = {"url": "local://fake", "timeout": 5}
    hook.on("agent.closed", _ctx("agent.closed", params))
    hook.on("run.started", _ctx("run.started", params, blocking=False, agent=None))
    hook.on("run.failed", _ctx("run.failed", params, agent=None))
    assert _methods(fake) == ["notify"] * 3
    assert fake.seen[1]["params"]["agent"] is None and "txn" not in fake.seen[1]["params"]
    remote("hang", name="slow")  # the send itself still has to finish within the timeout
    with pytest.raises(TimeoutError):
        hook.on("agent.closed", _ctx("agent.closed", {"url": "local://slow", "timeout": 0.05}))


def test_headers_reach_the_transport_and_a_credential_header_must_be_a_secret_reference(
    remote: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    got: dict[str, Any] = {}
    real = hook_module.transport_for

    def spy(url: str, **kw: Any) -> Any:
        got.update(kw)
        return real(url, **kw)

    monkeypatch.setattr(hook_module, "transport_for", spy)
    remote()
    headers = {"x-a": "1", "authorization": SecretRef(name="t")}
    RemoteHook().on("agent.opened", _ctx("agent.opened", {"url": "local://fake", "headers": headers}))
    assert got["headers"] == headers
    assert RemoteHook().check(None, {"url": "local://fake", "headers": headers}) == []
    (problem,) = RemoteHook().check(None, {"url": "local://fake", "headers": {"authorization": "Bearer plain-zzz"}})
    assert "params.headers.authorization" in problem and "plain-zzz" not in problem


@pytest.mark.parametrize(
    ("mode", "error"),
    [("refuse", "RemoteError"), ("hang", "TimeoutError"), ("crash", "RuntimeError"), ("wrong-id", "TimeoutError")],
)
def test_a_remote_that_refuses_hangs_crashes_or_answers_for_another_id_fails_the_hook(
    remote: Callable, mode: str, error: str
) -> None:
    remote(mode)
    ctx = _ctx("agent.opened", {"url": "local://fake", "timeout": 0.1})
    with pytest.raises(Exception) as raised:
        RemoteHook().on("agent.opened", ctx)
    assert type(raised.value).__name__ == error


@pytest.fixture
def plugin():
    register_plugin(
        "mas.lifecycle_hook.remote-hook-test",
        RemoteHook,
        shortcuts=["rhook"],
        attributes={"plugin_type": "lifecycle_hook"},
    )
    yield
    unregister_plugin("mas.lifecycle_hook.remote-hook-test")


def _session(*rows: dict[str, Any]) -> Any:
    infra = ResolvedInfra(hooks={r["id"]: r for r in rows}, active_hooks=list(rows))
    return lifecycle_session(infra, agent_ids=("a",), reveal=lambda ref: "tok", host_env={})


def _row(hook_id: str = "h", **extra: Any) -> dict[str, Any]:
    params = {"url": "local://fake", "timeout": 0.2, **extra.pop("params", {})}
    return {"id": hook_id, "plugin": "rhook", "params": params, **extra}


def test_the_runner_drives_prepare_commit_and_abort_and_the_notifies(remote: Callable, plugin: None) -> None:
    fake = remote()
    s = _session(_row())
    s.opened("a")
    assert _methods(fake) == ["prepare"]  # the remote hears commit only once the agent is really open
    s.commit_opened("a")
    s.closed("a")
    assert _methods(fake) == ["prepare", "commit", "notify"]
    fake.seen.clear()
    refusing = remote("refuse", name="no")
    s = _session(_row("one"), _row("two", on_error="fail", params={"url": "local://no"}))
    with pytest.raises(HookError, match="'two' failed on agent.opened"):
        s.opened("a")
    assert _methods(fake) == ["prepare", "abort"]  # `one` was prepared, so it hears abort
    assert _methods(refusing) == ["prepare", "abort"]  # the one that refused hears it too


def test_a_remote_that_hangs_follows_the_rows_on_error(remote: Callable, plugin: None) -> None:
    fake = remote("hang")
    _session(_row()).opened("a")  # log (default): the start goes on
    with pytest.raises(HookError, match="failed on agent.opened"):
        _session(_row(on_error="fail")).opened("a")
    assert "commit" not in _methods(fake)


def test_a_non_blocking_row_only_notifies(remote: Callable, plugin: None) -> None:
    fake = remote()
    s = _session(_row(blocking=False))
    s.opened("a")
    s.drain()
    assert _methods(fake) == ["notify"]


# -- the kit ---------------------------------------------------------------------------------------------------------


class TestRemoteHookConformance(LifecycleHookConformance):
    """The shipped example (``local://echo``) answers every method."""

    plugin_class = RemoteHook


@pytest.mark.parametrize("mode", ["ok", "refuse", "hang", "crash", "wrong-id", "refuse-commit"])
def test_the_kit_holds_against_each_kind_of_fake_remote(remote: Callable, mode: str) -> None:
    """A refusing, hanging, crashing or confused remote makes the hook raise, as it should: only the invariants that
    are about not raising may fail. Nothing leaks, the environment is not read, ``check`` stays pure."""
    remote(mode, name="kit")

    class Hook(RemoteHook):
        PARAMS_SCHEMA = {**RemoteHook.PARAMS_SCHEMA, "examples": [{"url": "local://kit", "timeout": 0.05}]}

    rows = {r[0]: r[2] for r in run_invariants(LifecycleHookSubject(Hook, "remote-hook"))}
    broken = {inv for inv, verdict in rows.items() if verdict != "ok"}
    assert broken <= ({"LH-04", "LH-07", "LH-09"} if mode != "ok" else set()), rows


def test_a_bind_failure_sends_prepare_and_abort_and_never_commit(remote: Callable, plugin: None) -> None:
    fake = remote()
    s = _session(_row())
    s.opened("a")
    s.agent_failed("a")  # the listener could not bind
    s.closed("a")
    s.commit_opened("a")
    assert _methods(fake) == ["prepare", "abort", "notify", "notify"]


def test_a_notify_to_a_hung_remote_is_cut_at_the_rows_timeout_s(remote: Callable, plugin: None) -> None:
    import time

    remote("hang")
    s = _session(_row(timeout_s=0.2, params={"timeout": 2}))
    s.opened("a")
    s.commit_opened("a")
    start = time.monotonic()
    s.closed("a")  # a blocking notify: the runner stops waiting at timeout_s, not at the hook's own timeout
    assert time.monotonic() - start < 1.0


def test_a_non_blocking_notify_to_a_hung_remote_runs_in_the_background_and_only_logs(
    remote: Callable, plugin: None, caplog: pytest.LogCaptureFixture
) -> None:
    import logging
    import time

    remote("hang")
    s = _session(_row(blocking=False, timeout_s=0.2, params={"timeout": 1}))
    start = time.monotonic()
    s.opened("a")
    assert time.monotonic() - start < 0.15  # the caller goes on at once
    with caplog.at_level(logging.WARNING):
        s.drain()
    assert "timed out on agent.opened after 0.2s" in caplog.text
