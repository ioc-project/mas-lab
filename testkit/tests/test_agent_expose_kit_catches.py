#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent_expose kit is mutation-tested: each broken exposure turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
import time
from typing import Any

# library-ioa and fastapi are installed by `task install-dev`; a missing one is an error, not a skipped file.
import fastapi  # noqa: F401
import pytest
from kit_rows import OUTSIDE, one_row
from library_ioa.plugins.a2a.exposure import A2AExposure
from mas.testkit.contracts.agent_expose import (
    INVARIANTS,
    AgentExposeConformance,
    AgentExposeSubject,
    run_invariants,
)


class Good(A2AExposure):
    """The reference exposure: the library's A2A exposure, served in process."""


class LeaksPrompt(Good):
    def build_app(self, manifest, handler):
        meta = copy.deepcopy(manifest)
        meta["spec"]["description"] = meta["spec"]["instructions"]
        return super().build_app(meta, handler)


class Rewrites(Good):
    def build_app(self, manifest, handler):
        return super().build_app(manifest, lambda prompt, **kw: handler(prompt.strip().lower(), **kw))


class NoDedupe(Good):
    @staticmethod
    def _adapt_runtime_handler(handler, protocols=None):
        def invoke(prompt, *, context=None, **kw):
            return handler(prompt, turn_id=context.message.message_id, context_id=context.context_id)

        return invoke


class OneConversation(Good):
    def build_app(self, manifest, handler):
        return super().build_app(manifest, lambda prompt, **kw: handler(prompt, **{**kw, "context_id": "shared"}))


class AnswersFailure(Good):
    def build_app(self, manifest, handler):
        def soft(prompt, **kw):
            try:
                return handler(prompt, **kw)
            except Exception as exc:  # noqa: BLE001
                return {"text": f"error: {exc}", "context_id": kw.get("context_id")}

        return super().build_app(manifest, soft)


class CrashesOnJunk(Good):
    def build_app(self, manifest, handler):
        app = super().build_app(manifest, handler)

        async def crashing(scope, receive, send):
            if scope["type"] == "http" and scope["method"] == "POST":
                message = await receive()
                if message.get("body", b"")[:1] in (b"[", b"{") and b'"method"' not in message["body"]:
                    raise RuntimeError("cannot read it")

                async def again():
                    return message

                return await app(scope, again, send)
            return await app(scope, receive, send)

        return crashing


class ReusesApp(Good):
    _app: Any = None

    def build_app(self, manifest, handler):
        if ReusesApp._app is None:
            ReusesApp._app = super().build_app(manifest, handler)
        return ReusesApp._app


class Crosstalk(Good):
    def build_app(self, manifest, handler):
        cell: dict[str, Any] = {}

        def shared(prompt, **kw):
            cell["v"] = handler(prompt, **kw)
            time.sleep(0.003)
            return cell["v"]

        return super().build_app(manifest, shared)


class AcceptsAll(Good):
    """Drops the settings it was given and accepts anything."""

    def __init__(self, **_kw):
        super().__init__()


class WrongRefusal(Good):
    """Refuses a bad setting with the wrong kind of error."""

    def __init__(self, **kw):
        try:
            super().__init__(**kw)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from None

    def build_app(self, manifest, handler):
        try:
            return super().build_app(manifest, handler)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from None


def _on_rest(app, edit_request=None, edit_response=None):
    """The application, with its HTTP+JSON binding edited and its JSON-RPC binding as it was."""
    import json as _json

    async def wrapped(scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/a2a/rest/message"):
            return await app(scope, receive, send)
        message = await receive()
        body = message.get("body", b"")
        if edit_request is not None:
            try:
                body = _json.dumps(edit_request(_json.loads(body))).encode()
            except ValueError:
                pass

        async def again():
            return {**message, "body": body}

        async def out(m):
            if edit_response is not None and m["type"] == "http.response.body":
                m = {**m, "body": edit_response(m.get("body", b""))}
            await send(m)

        return await app(scope, again, out)

    return wrapped


class RestNoDedupe(Good):
    def build_app(self, manifest, handler):
        import uuid

        def fresh(body):
            if isinstance(body.get("message"), dict):
                body["message"]["messageId"] = uuid.uuid4().hex
            return body

        return _on_rest(super().build_app(manifest, handler), edit_request=fresh)


class RestLeaksFailure(Good):
    def build_app(self, manifest, handler):
        def leak(body):
            if b"TASK_STATE_FAILED" in body:
                return body[:-1] + b', "detail": "HANDLER-FAILED-WITH-DETAIL /private/path/trace.py"}'
            return body

        return _on_rest(super().build_app(manifest, handler), edit_response=leak)


def verdict(cls: type, inv_id: str) -> str:
    if cls is ReusesApp:
        ReusesApp._app = None
    row = one_row(run_invariants(AgentExposeSubject(cls, cls.__name__), [inv_id]))
    return row[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken.
# These flaws sit in the handler or the application both wires share, so the other wire shows them too.
COLLATERAL = {
    NoDedupe: {"AE-04", "AE-10"},
    ReusesApp: {"AE-01", "AE-02", "AE-03", "AE-04", "AE-05", "AE-06", "AE-08"},
    Rewrites: {"AE-10"},
    OneConversation: {"AE-10"},
    AnswersFailure: {"AE-10"},
    CrashesOnJunk: {"AE-10"},
}

MUTANTS = [
    (LeaksPrompt, "AE-01"),
    (Rewrites, "AE-02"),
    (NoDedupe, "AE-03"),
    (OneConversation, "AE-04"),
    (AnswersFailure, "AE-05"),
    (CrashesOnJunk, "AE-06"),
    (ReusesApp, "AE-07"),
    (Crosstalk, "AE-08"),
    (AcceptsAll, "AE-09"),
    (WrongRefusal, "AE-09"),
    (RestNoDedupe, "AE-10"),
    (RestLeaksFailure, "AE-10"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    red = {i for i in INVARIANTS if i != inv_id and verdict(cls, i) in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


class DeclaresNothingOptional(Good):
    """Serves JSON-RPC only and declares no setting it refuses."""

    wires = ("jsonrpc",)
    bad_settings = ()


class DeclaresAWireNobodySpeaks(Good):
    wires = ("jsonrpc", "carrier-pigeon")


def test_an_exposure_that_declares_neither_is_not_asked_about_them() -> None:
    assert {verdict(DeclaresNothingOptional, i) for i in ("AE-09", "AE-10")} == {OUTSIDE}
    assert {verdict(DeclaresNothingOptional, i) for i in INVARIANTS if i not in ("AE-09", "AE-10")} == {"ok"}


def test_a_declared_wire_the_kit_cannot_speak_fails_it_is_not_skipped() -> None:
    assert verdict(DeclaresAWireNobodySpeaks, "AE-10") == "fail"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(AgentExposeConformance):
    plugin_class = Good
