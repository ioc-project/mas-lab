#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The secret decisions are read off tables: where a secret may go (``secret_egress``) and when the resolver serves
from its cache (``secret_cache``)."""

from __future__ import annotations

import pytest
from mas.runtime.machines import spec
from mas.runtime.secrets.transport import PlainHttpRefused, check_plain_http


@pytest.mark.parametrize(
    ("url", "refusal"),
    [
        ("https://example.com/x", None),
        ("wss://example.com/x", None),
        ("http://127.0.0.1:8080/x", None),
        ("http://localhost/x", None),
        ("http://[::1]:9/x", None),
        ("http://example.com/x", "plain http"),
        ("ftp://example.com/x", "plain http"),
        ("https://u:p@example.com/x", "plain host and port"),
        ("https://example.com\\@evil.test/x", "plain host and port"),
        ("https://exa mple.com/x", "plain host and port"),
        ("http://user@localhost/x", "plain host and port"),
        ("http://example.com\\@localhost/x", "plain host and port"),
    ],
)
def test_egress_refusals_follow_the_table(url: str, refusal: str | None) -> None:
    if refusal is None:
        check_plain_http(url)
        return
    with pytest.raises(PlainHttpRefused, match=refusal):
        check_plain_http(url)


@pytest.mark.parametrize("secure", ["no", "yes"])
@pytest.mark.parametrize("loopback", ["no", "yes"])
@pytest.mark.parametrize("clean", ["no", "yes"])
def test_egress_table_is_total_and_plain_http_is_checked_first(secure: str, loopback: str, clean: str) -> None:
    machine = spec.load("secret_egress")
    out = spec.step(machine, (secure, loopback, clean), "check")[1]
    if secure == "no" and loopback == "no":
        assert out == "refuse_plain"
    else:
        assert out == ("ok" if clean == "yes" else "refuse_unsafe")


@pytest.mark.parametrize("held", ["no", "yes"])
@pytest.mark.parametrize("token", ["none", "same", "other"])
@pytest.mark.parametrize("ttl", ["off", "on"])
def test_cache_table_serves_only_a_live_entry_with_the_same_token(held: str, token: str, ttl: str) -> None:
    machine = spec.load("secret_cache")
    state = (held, token, ttl)
    assert spec.step(machine, state, "lookup")[1] == ("serve" if held == "yes" and token == "same" else "fetch")
    assert spec.step(machine, state, "keep")[1] == ("cache" if token != "none" and ttl == "on" else "skip")
