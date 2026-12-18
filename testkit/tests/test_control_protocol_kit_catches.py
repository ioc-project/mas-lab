#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The control_protocol kit is mutation-tested: each broken server turns its named invariant red."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from kit_rows import OUTSIDE, one_row
from mas.library.standard.plugins.control.rpc import ControlRpcProtocol, ControlRpcServer, _jsonable, _tokens_match
from mas.testkit.contracts.control_protocol import (
    INVARIANTS,
    ControlProtocolConformance,
    ControlProtocolSubject,
    run_invariants,
)


class Good(ControlRpcProtocol):
    """The reference protocol: the library's JSON-lines server."""


def _protocol(server_cls: type) -> type:
    class Protocol(ControlRpcProtocol):
        def server(self, control, *, path=None, host=None, port=0, token="", hub=None):
            if server_cls is _NoSetupCheck:
                return ControlRpcServer(
                    control, path, host=host or ("127.0.0.1" if path is None else None), token=token
                )
            return server_cls(control, path, host=host, port=port, token=token, hub=hub)

    Protocol.__name__ = server_cls.__name__
    return Protocol


class _NoSetupCheck(ControlRpcServer):
    pass


class Truncates(ControlRpcServer):
    def _dispatch(self, request):
        return super()._dispatch({**request, "session_id": str(request.get("session_id") or "")[:64]})


class AnyMethod(ControlRpcServer):
    def _dispatch(self, request):
        method = str(request.get("method") or "")
        if method.startswith("_") and _tokens_match(self.token, str(request.get("token") or "")):
            return getattr(self.control, method)(str(request.get("session_id") or ""))
        return super()._dispatch(request)


class NoToken(ControlRpcServer):
    def _dispatch(self, request):
        return super()._dispatch({**request, "token": self.token})


class Untyped(ControlRpcServer):
    def _dispatch(self, request):
        if not _tokens_match(self.token, str(request.get("token") or "")):
            return super()._dispatch(request)
        try:
            return super()._dispatch(request)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(str(exc)) from None


class _Loop(ControlRpcServer):
    """A server loop of its own, with one flaw switched on."""

    dies_on_junk = False
    fixed_id = False
    raw_result = False

    async def _handle(self, reader, writer):
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                request = None
                try:
                    request = json.loads(raw.decode())
                    result = await asyncio.to_thread(self._dispatch, request)
                    body = result if self.raw_result else _jsonable(result)
                    reply = {"id": 1 if self.fixed_id else request.get("id"), "ok": True, "result": body}
                    line = json.dumps(reply)
                except json.JSONDecodeError:
                    if self.dies_on_junk:
                        self._server.close()  # the listener goes; this connection is the last
                        return
                    line = json.dumps({"id": None, "ok": False, "error": {"type": "JSONDecodeError", "message": "bad"}})
                except Exception as exc:  # noqa: BLE001
                    rid = 1 if self.fixed_id else (request.get("id") if isinstance(request, dict) else None)
                    line = json.dumps(
                        {"id": rid, "ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}
                    )
                writer.write((line + "\n").encode())
                await writer.drain()
        finally:
            writer.close()


class DiesOnJunk(_Loop):
    dies_on_junk = True


class FixedId(_Loop):
    fixed_id = True


class RawResult(_Loop):
    raw_result = True


class KeepsSocket(ControlRpcServer):
    """``close`` forgets the listener without closing it."""

    async def close(self):
        self._server = None
        self._bound = None


class StreamNoToken(ControlRpcServer):
    """Subscribes a caller to the exchange stream whatever token it brought."""

    async def _stream_exchanges(self, request, reader, writer):
        await super()._stream_exchanges({**request, "token": self.token}, reader, writer)


class StreamLeaks(ControlRpcServer):
    """Leaves its subscriber on the hub when the caller hangs up."""

    async def _stream_exchanges(self, request, reader, writer):
        hub = self._require_hub()
        original = hub.unsubscribe
        hub.unsubscribe = lambda session, queue: None
        try:
            await super()._stream_exchanges(request, reader, writer)
        finally:
            hub.unsubscribe = original


def verdict(server_cls: type | None, inv_id: str) -> str:
    plugin = Good if server_cls is None else _protocol(server_cls)
    row = one_row(run_invariants(ControlProtocolSubject(plugin, plugin.__name__), [inv_id]))
    return row[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken.
# The loops of their own and the server that listens on tcp have no exchange stream on the unix path.
COLLATERAL: dict[type, set[str]] = {
    Truncates: set(),
    FixedId: {"CP2-10"},
    DiesOnJunk: {"CP2-10"},
    RawResult: {"CP2-10"},
    _NoSetupCheck: {"CP2-10"},
}

MUTANTS: list[tuple[type, str]] = [
    (Truncates, "CP2-01"),
    (AnyMethod, "CP2-02"),
    (NoToken, "CP2-03"),
    (Untyped, "CP2-04"),
    (DiesOnJunk, "CP2-05"),
    (FixedId, "CP2-06"),
    (RawResult, "CP2-07"),
    (KeepsSocket, "CP2-08"),
    (_NoSetupCheck, "CP2-09"),
    (StreamNoToken, "CP2-10"),
    (StreamLeaks, "CP2-10"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(None, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    red = {i for i in INVARIANTS if i != inv_id and verdict(cls, i) in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


class NoHub(ControlRpcProtocol):
    """A protocol whose server takes no exchange hub: it declares no exchange stream."""

    def server(self, control, *, path=None, host=None, port=0, token=""):
        return ControlRpcServer(control, path, host=host, port=port, token=token)


def test_a_protocol_that_declares_no_exchange_stream_is_not_asked_about_it() -> None:
    assert one_row(run_invariants(ControlProtocolSubject(NoHub, "no-hub"), ["CP2-10"]))[2] == OUTSIDE
    # the others still hold it (a server that declares the hub and ignores it is the mutant _NoSetupCheck, CP2-10)
    assert verdict_of(NoHub, "CP2-01") == "ok"


def verdict_of(plugin: type, inv_id: str) -> str:
    return one_row(run_invariants(ControlProtocolSubject(plugin, plugin.__name__), [inv_id]))[2]


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(ControlProtocolConformance):
    plugin_class = Good


_ = (Path, Any)
