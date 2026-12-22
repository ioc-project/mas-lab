#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An LLM leaf lists its models and probes its endpoint; its failures say whether the request left."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from mas.runtime.contracts.provider_directory import Listing, ScanUnsupported
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import scanner_of
from mas.testkit.contracts.llm_provider import KEY, FakeTransport, LlmProviderSubject


def leaf(respond, name: str = "openai"):
    transport = FakeTransport(respond)
    return transport, LlmProviderSubject(lambda: None, name).provider(transport)


def refused(request):
    raise httpx.ConnectError("refused", request=request)


def timed_out(request):
    raise httpx.ReadTimeout("no answer", request=request)


def test_it_lists_the_models_of_its_endpoint_with_the_key_in_a_header() -> None:
    transport, provider = leaf(lambda r: httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]}, request=r))
    assert asyncio.run(provider.listing()) == ("m1", "m2")
    request = transport.requests[0]
    assert request.method == "GET" and request.url.path.endswith("/models")
    assert request.headers["authorization"] == f"Bearer {KEY}" and KEY not in str(request.url)


def test_a_protocol_that_cannot_list_says_so() -> None:
    _, provider = leaf(lambda r: httpx.Response(200, json={}, request=r), "bedrock")
    with pytest.raises(ScanUnsupported):
        asyncio.run(provider.listing())


def test_a_bad_list_is_an_application_failure() -> None:
    _, provider = leaf(lambda r: httpx.Response(200, json={"nope": 1}, request=r))
    with pytest.raises(ClassifiedFailure) as raised:
        asyncio.run(provider.listing())
    assert raised.value.failure_class is FailureClass.APPLICATION and raised.value.code == "BAD_LISTING"


def test_its_listing_is_a_directory_scanner() -> None:
    from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory

    _, provider = leaf(lambda r: httpx.Response(200, json={"data": [{"id": "z"}, {"id": "a"}]}, request=r))
    directory = StandardProviderDirectory()
    directory.declare(
        [Listing(provider="p", kind="llm", names=("*",), claim="discovered")], {"p": scanner_of(provider)}
    )
    asyncio.run(directory.refresh())
    assert directory.listings()[0].names == ("a", "z")


def test_a_refused_connection_was_not_sent_and_a_timeout_after_the_request_was() -> None:
    for respond, sent in ((refused, False), (timed_out, True)):
        _, provider = leaf(respond)
        with pytest.raises(ClassifiedFailure) as chat:
            asyncio.run(provider.achat_completion(model="m", messages=[{"role": "user", "content": "q"}]))
        assert chat.value.sent is sent
        with pytest.raises(ClassifiedFailure) as listed:
            asyncio.run(provider.listing())
        assert listed.value.sent is sent


def test_a_status_after_the_request_is_sent() -> None:
    _, provider = leaf(lambda r: httpx.Response(503, text="down", request=r))
    with pytest.raises(ClassifiedFailure) as chat:
        asyncio.run(provider.achat_completion(model="m", messages=[{"role": "user", "content": "q"}]))
    assert chat.value.sent is True


def test_probe_is_cheap_and_never_raises() -> None:
    transport, provider = leaf(lambda r: httpx.Response(401, json={}, request=r))
    assert asyncio.run(provider.probe()).ok is True  # the endpoint answered; the key is another matter
    assert len(transport.requests) == 1 and transport.requests[0].method == "GET"
    assert asyncio.run(leaf(refused)[1].probe()).ok is False
    assert asyncio.run(leaf(timed_out)[1].probe()).ok is False
    assert asyncio.run(leaf(lambda r: httpx.Response(502, text="bad", request=r))[1].probe()).ok is False
    assert asyncio.run(leaf(lambda r: httpx.Response(200, json={}, request=r), "bedrock")[1].probe()).ok is True


def test_a_rate_limiting_endpoint_is_up() -> None:
    answer = asyncio.run(leaf(lambda r: httpx.Response(429, text="slow down", request=r))[1].probe())
    assert answer.ok is True and answer.error == ""
