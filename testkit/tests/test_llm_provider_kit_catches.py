#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The llm_provider kit is mutation-tested: each broken provider turns its named invariant red.

Every registered provider (17) is run offline, over an in-memory transport and a memory secret store."""

from __future__ import annotations

import copy
import json
from typing import Any

import httpx
import pytest
from kit_rows import one_row
from mas.runtime.registry import get_registry
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.classify import classify_llm_failure
from mas.runtime.reliability.provider_caps import Probe, mark_unsent, request_sent
from mas.runtime.secrets.ref import parse_secret_ref
from mas.runtime.secrets.transport import PlainHttpRefused, reveal_headers_for
from mas.testkit.contracts.llm_provider import (
    INVARIANTS,
    KEY,
    FakeTransport,
    LlmProviderConformance,
    LlmProviderSubject,
    declared,
    run_invariants,
)


class GoodProvider:
    """A reference provider on the chat-completions wire."""

    flaw = ""

    def __init__(self, transport: FakeTransport, row: dict) -> None:
        self.transport = transport
        self.api_base = row["api_base"]
        self.ref = parse_secret_ref(row["api_key"], field="api_key")
        self.resolver = row["secret_resolver"]
        self.calls = 0
        self.timeout = row.get("timeout")

    @property
    def client(self) -> httpx.AsyncClient:
        if self.transport is None:
            self._own = getattr(self, "_own", None) or httpx.AsyncClient(timeout=self.timeout)
            return self._own
        return self.transport.aclient

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.api_base!r})"

    def _headers(self) -> dict[str, str]:
        try:
            got = reveal_headers_for(self.api_base, {"Authorization": self.ref}, what="API key", resolver=self.resolver)
        except PlainHttpRefused as exc:
            raise mark_unsent(
                ClassifiedFailure(str(exc), failure_class=FailureClass.FATAL, code="PLAIN_HTTP_KEY")
            ) from None
        return {"Authorization": "Bearer " + got["Authorization"], "Content-Type": "application/json"}

    def _payload(self, model, messages, tools, max_tokens, max_completion_tokens, temperature) -> dict:
        payload: dict[str, Any] = {"model": model, "messages": copy.deepcopy(messages), "temperature": temperature}
        limit = max_completion_tokens if max_completion_tokens is not None else max_tokens
        if limit is not None:
            payload["max_tokens"] = limit
        if tools:
            payload["tools"] = copy.deepcopy(tools)
        return payload

    def _message(self, data: dict) -> dict:
        message = dict(data["choices"][0]["message"])
        message.pop("reasoning_content", None)
        message["finish_reason"] = data["choices"][0].get("finish_reason")
        if data.get("usage"):
            message["usage"] = dict(data["usage"])
        return message

    def _fail(self, exc: BaseException, resp: httpx.Response | None) -> ClassifiedFailure:
        classified = classify_llm_failure(exc)
        failure = ClassifiedFailure("LLM request failed", failure_class=classified.failure_class, code=classified.code)
        failure.sent = request_sent(exc)
        return failure

    async def _get(self, url: str, headers: dict[str, str]) -> httpx.Response:
        try:
            resp = await self.client.get(url, headers=headers)
            resp.raise_for_status()
            return resp
        except Exception as exc:  # noqa: BLE001
            raise self._fail(exc, None) from None

    async def listing(self) -> tuple[str, ...]:
        resp = await self._get(self.api_base.rstrip("/") + "/models", self._headers())
        try:
            return tuple(item["id"] for item in resp.json()["data"])
        except (KeyError, TypeError, ValueError):
            raise ClassifiedFailure("bad list", failure_class=FailureClass.APPLICATION, code="BAD_LISTING") from None

    async def probe(self) -> Probe:
        try:
            await self._get(self.api_base.rstrip("/") + "/models", self._headers())
        except ClassifiedFailure as exc:
            return Probe(ok=False, error=str(exc))
        return Probe(ok=True)

    async def achat_completion(
        self,
        *,
        model,
        messages,
        tools=None,
        temperature=0.7,
        max_tokens=None,
        max_completion_tokens=None,
        stream=False,
        on_stream_chunk=None,
        reasoning=None,
        **_,
    ) -> dict:
        self.calls += 1
        headers = self._headers()
        payload = self._payload(model, messages, tools, max_tokens, max_completion_tokens, temperature)
        url = self.api_base.rstrip("/") + "/chat/completions"
        resp = None
        failure: ClassifiedFailure | BaseException
        try:
            if stream:
                return await self._stream(url, {**payload, "stream": True}, headers, on_stream_chunk)
            resp = await self.client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            return self._message(resp.json())
        except ClassifiedFailure as exc:
            failure = exc
        except Exception as exc:  # noqa: BLE001
            failure = self._fail(exc, resp)
        failure.__cause__ = failure.__context__ = None  # a vendor's response never travels with the failure
        raise failure

    async def _stream(self, url, payload, headers, on_chunk) -> dict:
        parts: list[str] = []
        calls: dict[int, dict] = {}
        finish = ""
        async with self.client.stream("POST", url, json=payload, headers=headers) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                chunk = json.loads(line[5:])
                if "error" in chunk:
                    raise ClassifiedFailure("stream failed", failure_class=FailureClass.TRANSIENT, code="STREAM")
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    finish = choice.get("finish_reason") or finish
                    text = delta.get("content")
                    if text:
                        parts.append(text)
                        if on_chunk:
                            on_chunk(text)
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(
                            tc["index"], {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                        )
                        slot["id"] = tc.get("id") or slot["id"]
                        slot["function"]["name"] += (tc.get("function") or {}).get("name") or ""
                        slot["function"]["arguments"] += (tc.get("function") or {}).get("arguments") or ""
        message: dict[str, Any] = {"role": "assistant", "content": "".join(parts) or None}
        if calls:
            message["tool_calls"] = [calls[i] for i in sorted(calls)]
        if finish:
            message["finish_reason"] = finish
        return message


def _build(cls: type) -> Any:
    return lambda transport, params: cls(
        transport,
        {"api_base": "http://127.0.0.1:9/v1", "api_key": {"secret": "kit-key"}, **_row(), **params},
    )


def _row() -> dict:
    from mas.testkit.contracts.llm_provider import _resolver

    return {"secret_resolver": _resolver()}


class DropsText(GoodProvider):
    def _message(self, data):
        return {**super()._message(data), "content": None}


class ArgsAsObject(GoodProvider):
    def _message(self, data):
        message = super()._message(data)
        for call in message.get("tool_calls") or []:
            call["function"]["arguments"] = json.loads(call["function"]["arguments"])
        return message


class DropsSystem(GoodProvider):
    def _payload(self, model, messages, *a):
        return super()._payload(model, [m for m in messages if m.get("role") != "system"], *a)


class WrongModel(GoodProvider):
    def _payload(self, model, *a):
        return super()._payload("default-model", *a)


class BothLimits(GoodProvider):
    def _payload(self, model, messages, tools, max_tokens, max_completion_tokens, temperature):
        payload = super()._payload(model, messages, tools, max_tokens, max_completion_tokens, temperature)
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if max_completion_tokens is not None:
            payload["max_completion_tokens"] = max_completion_tokens
        return payload


class KeyInBody(GoodProvider):
    def _payload(self, *a):
        return {**super()._payload(*a), "api_key": KEY}


class AnyHost(GoodProvider):
    def _headers(self):
        from mas.runtime.secrets.transport import reveal_mapping

        return {"Authorization": "Bearer " + reveal_mapping({"a": self.ref}, resolver=self.resolver)["a"]}


class AnswersErrors(GoodProvider):
    async def achat_completion(self, **kw):
        try:
            return await super().achat_completion(**kw)
        except ClassifiedFailure:
            return {"content": "Sorry, the model is not available.", "role": "assistant"}


class RawErrors(GoodProvider):
    def _fail(self, exc, resp):
        return exc


class EchoesVendor(GoodProvider):
    def _fail(self, exc, resp):
        text = resp.text if resp is not None else ""
        return ClassifiedFailure(f"LLM request failed: {text}", failure_class=FailureClass.APPLICATION)


class Mutates(GoodProvider):
    def _payload(self, model, messages, *a):
        if messages and messages[0].get("role") == "system":
            messages.pop(0)
        return super()._payload(model, messages, *a)


class Drifts(GoodProvider):
    def _payload(self, *a):
        payload = super()._payload(*a)
        if self.calls > 2:
            payload["user"] = f"turn-{self.calls}"
        return payload


class DropsStreamTail(GoodProvider):
    async def _stream(self, url, payload, headers, on_chunk):
        out = await super()._stream(url, payload, headers, on_chunk)
        if out.get("content"):
            out["content"] = out["content"][:-1]
        return out


class StreamErrorAnswers(GoodProvider):
    async def _stream(self, url, payload, headers, on_chunk):
        try:
            return await super()._stream(url, payload, headers, on_chunk)
        except (ClassifiedFailure, httpx.HTTPError):
            return {"role": "assistant", "content": "partial"}


class ReasoningInContent(GoodProvider):
    def _message(self, data):
        message = dict(data["choices"][0]["message"])
        if message.get("reasoning_content"):
            message["content"] = f"<think>{message.pop('reasoning_content')}</think>{message['content']}"
        return message


class UsageNotData(GoodProvider):
    """Reports usage as a set of numbers: it cannot be written to the cache file, so nothing is ever cached."""

    def _message(self, data):
        message = super()._message(data)
        message["usage"] = {"prompt_tokens": {4, 5}, "total_tokens": 6}
        return message


class IgnoresTimeout(GoodProvider):
    @property
    def client(self) -> httpx.AsyncClient:
        if self.transport is None:
            self._own = getattr(self, "_own", None) or httpx.AsyncClient(timeout=60)
            return self._own
        return self.transport.aclient


class ListingLeaksKey(GoodProvider):
    async def listing(self):
        resp = await self._get(self.api_base.rstrip("/") + f"/models?key={KEY}", self._headers())
        return tuple(item["id"] for item in resp.json()["data"])


class ListingCaches(GoodProvider):
    async def listing(self):
        if not hasattr(self, "_names"):
            self._names = await super().listing()
        return self._names


class ListingRawErrors(GoodProvider):
    async def listing(self):
        resp = await self.client.get(self.api_base.rstrip("/") + "/models", headers=self._headers())
        resp.raise_for_status()
        return tuple(item["id"] for item in resp.json()["data"])


class ProbeSendsPrompt(GoodProvider):
    async def probe(self):
        try:
            await self.client.post(
                self.api_base.rstrip("/") + "/chat/completions",
                json={"model": "m", "messages": [{"role": "user", "content": "ping"}]},
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            return Probe(ok=False, error=type(exc).__name__)
        return Probe(ok=True)


class ProbeRaises(GoodProvider):
    async def probe(self):
        resp = await self._get(self.api_base.rstrip("/") + "/models", self._headers())
        return Probe(ok=resp.status_code == 200)


class ProbeAlwaysOk(GoodProvider):
    async def probe(self):
        return Probe(ok=True)


class AlwaysSent(GoodProvider):
    def _fail(self, exc, resp):
        failure = super()._fail(exc, resp)
        failure.sent = True
        return failure


class NeverSent(GoodProvider):
    def _fail(self, exc, resp):
        failure = super()._fail(exc, resp)
        failure.sent = False
        return failure


class PlainHttpSaysSent(GoodProvider):
    def _headers(self):
        try:
            return super()._headers()
        except ClassifiedFailure as exc:
            exc.sent = True
            exc.request_left = True
            raise


def verdict(cls: type, inv_id: str) -> str:
    row = one_row(run_invariants(LlmProviderSubject(lambda: None, "openai", _build(cls)), [inv_id]))
    return row[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken.
COLLATERAL = {
    DropsText: {"LP-13"},
    Mutates: {"LP-03"},
    UsageNotData: set(),
    KeyInBody: {"LP-12"},
    ReasoningInContent: {"LP-12"},
    DropsStreamTail: {"LP-13"},
    DropsSystem: set(),
    RawErrors: {"LP-09"},
    EchoesVendor: {"LP-18"},
    AnswersErrors: {"LP-07", "LP-09", "LP-12", "LP-15", "LP-18"},
    AnyHost: {"LP-18"},
}

MUTANTS = [
    (DropsText, "LP-01"),
    (ArgsAsObject, "LP-02"),
    (DropsSystem, "LP-03"),
    (WrongModel, "LP-04"),
    (BothLimits, "LP-05"),
    (KeyInBody, "LP-06"),
    (AnyHost, "LP-07"),
    (AnswersErrors, "LP-08"),
    (EchoesVendor, "LP-09"),
    (Mutates, "LP-10"),
    (Drifts, "LP-11"),
    (DropsStreamTail, "LP-12"),
    (StreamErrorAnswers, "LP-12"),
    (ReasoningInContent, "LP-13"),
    (UsageNotData, "LP-14"),
    (IgnoresTimeout, "LP-15"),
    (ListingLeaksKey, "LP-16"),
    (ListingCaches, "LP-16"),
    (ListingRawErrors, "LP-16"),
    (ProbeSendsPrompt, "LP-17"),
    (ProbeRaises, "LP-17"),
    (ProbeAlwaysOk, "LP-17"),
    (AlwaysSent, "LP-18"),
    (NeverSent, "LP-18"),
    (PlainHttpSaysSent, "LP-18"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(GoodProvider, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_a_bare_transport_error_is_caught() -> None:
    assert verdict(RawErrors, "LP-08") in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    red = {i for i in INVARIANTS if i != inv_id and verdict(cls, i) in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_every_provider_declares_a_timeout_listing_and_probe_of_its_own() -> None:
    assert {n: declared(LlmProviderSubject(lambda: None, n)) for n in _registered()} == {
        n: {"timeout", "listing", "probe", "typed_sent"} for n in _registered()
    }


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(LlmProviderConformance):
    build = staticmethod(_build(GoodProvider))


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "llm_provider")


def test_sixteen_registered_providers_are_run() -> None:
    assert len(_registered()) == 16
