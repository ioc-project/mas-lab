#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A refused model call says why: the server's reason, or the page a gateway in front of it returned."""

from __future__ import annotations

import httpx
import pytest
from mas.runtime.reliability.classify import classify_llm_http_error


def _error(status: int, **body: object) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://llm.example/v1/chat/completions", json={"model": "azure/gpt-4o"})
    response = httpx.Response(status, request=request, **body)  # type: ignore[arg-type]
    return httpx.HTTPStatusError("failed", request=request, response=response)


def test_a_gateway_page_is_shown_without_its_tags() -> None:
    page = "<html><head><title>403 Forbidden</title></head><body><center><h1>403 Forbidden</h1></center></body></html>"
    text = classify_llm_http_error(_error(403, text=page))
    assert "HTTP 403 (model 'azure/gpt-4o' at llm.example): 403 Forbidden 403 Forbidden." in text
    assert "<" not in text


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_the_provider_reason_is_shown_for_every_status(status: int) -> None:
    text = classify_llm_http_error(_error(status, json={"error": {"message": "key not allowed to use this model"}}))
    assert f"HTTP {status}" in text and "key not allowed to use this model" in text


def test_a_long_reason_is_cut_and_urls_lose_their_query() -> None:
    text = classify_llm_http_error(_error(502, text="bad " * 200 + " https://u:pw@x.example/p?key=SECRET"))
    assert "..." in text and len(text) < 500
    short = classify_llm_http_error(_error(502, text="see https://u:pw@x.example/p?key=SECRET now"))
    assert "SECRET" not in short and "pw@" not in short and "https://x.example/p" in short


def test_an_empty_body_adds_nothing() -> None:
    assert classify_llm_http_error(_error(502)).endswith("(model 'azure/gpt-4o' at llm.example).")


def test_a_gateway_refusal_is_transient_and_a_provider_refusal_is_not() -> None:
    from mas.runtime.reliability.classify import FailureClass, classify_http_exception

    gateway = classify_http_exception(_error(403, text="<html><h1>403 Forbidden</h1></html>"))
    assert gateway.failure_class == FailureClass.TRANSIENT and gateway.code == "GATEWAY_REFUSED"
    assert "gateway refused" in classify_llm_http_error(_error(403, text="<html><h1>403 Forbidden</h1></html>"))
    provider = classify_http_exception(_error(403, json={"error": {"message": "invalid key"}}))
    assert provider.failure_class == FailureClass.FATAL and provider.code == "HTTP_403"
    assert "gateway refused" not in classify_llm_http_error(_error(403, json={"error": {"message": "invalid key"}}))


def test_a_load_balancer_page_or_header_is_a_gateway_refusal_for_401_and_403() -> None:
    from mas.runtime.reliability.classify import is_gateway_refusal

    assert is_gateway_refusal(_error(401, text="<html><h1>401 Authorization Required</h1></html>").response)
    assert is_gateway_refusal(_error(403, json={"error": "x"}, headers={"server": "awselb/2.0"}).response)
    assert not is_gateway_refusal(_error(401, json={"error": {"message": "bad key"}}).response)
    assert not is_gateway_refusal(_error(401, text="Invalid API key").response)
    assert not is_gateway_refusal(_error(403, json={"Message": "denied"}).response)
    assert not is_gateway_refusal(None)
    assert not is_gateway_refusal(_error(500, text="<html>oops</html>").response)
