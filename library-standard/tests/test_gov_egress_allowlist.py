#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``gov_egress_allowlist``: block a tool call to an unlisted host."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.governance.egress_allowlist import (
    ArgumentsTooLarge,
    EgressAllowlistPlugin,
    host_allowed,
    hosts_in,
)
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision

CONFIG = KernelConfig()


def _tool(args: dict | None, op: str = "TOOL_CALL") -> EgressIntentView:
    return EgressIntentView(op=op, destructive=False, correlation_id=1, tool_name="fetch", tool_arguments=args)


def _plugin(**kw) -> EgressAllowlistPlugin:
    return EgressAllowlistPlugin(**kw)


def test_an_unlisted_host_and_allows_a_listed_one() -> None:
    # kills: never blocking; blocking a listed host; an allow-list read as a substring match
    plugin = _plugin(allowed_hosts=["api.example.com", "*.internal.example.com"])
    assert plugin.evaluate_egress(_tool({"url": "https://api.example.com/x"}), config=CONFIG)[0] == GovDecision.ALLOW
    assert (
        plugin.evaluate_egress(_tool({"a": ["http://svc.internal.example.com"]}), config=CONFIG)[0] == GovDecision.ALLOW
    )
    for bad in (
        "https://evil.test/x",
        "https://api.example.com.evil.test/",
        "https://api.example.com@evil.test/",
        "https://internal.example.com.evil.test/",
        "https://example.com/",
    ):
        decision, _, reason = plugin.evaluate_egress(_tool({"nested": {"u": bad}}), config=CONFIG)
        assert decision == GovDecision.BLOCK, bad
        assert "evil" not in reason  # the reason never repeats the url


def test_only_tool_calls_are_judged() -> None:
    plugin = _plugin(allowed_hosts=["ok.example.com"])
    assert (
        plugin.evaluate_egress(_tool({"url": "https://evil.test"}, op="LLM_CALL"), config=CONFIG)[0]
        == GovDecision.ALLOW
    )


@pytest.mark.parametrize("bad", [[], ["*"], ["https://a.example.com"], ["a.example.com:443"], ["a/b"], [""]])
def test_an_empty_or_loose_allow_list_is_refused_at_start(bad) -> None:
    # kills: an empty list read as "no restriction" (or "block all"), a bare wildcard, a url as a host
    with pytest.raises(ValueError):
        EgressAllowlistPlugin(allowed_hosts=bad)


def test_an_argument_tree_past_a_bound_is_blocked_not_truncated() -> None:
    # kills: padding or deep nesting hiding an unlisted url (the walk used to stop and return no host)
    plugin = _plugin(allowed_hosts=["ok.example.com"])
    deep: dict = {"u": "https://evil.test"}
    for _ in range(50):
        deep = {"d": deep}
    many = {"k": ["x"] * 1000 + ["https://evil.test"]}
    for args in (deep, many):
        with pytest.raises(ArgumentsTooLarge):
            hosts_in(args)
        decision, _, reason = plugin.evaluate_egress(_tool(args), config=CONFIG)
        assert decision == GovDecision.BLOCK and "too large or too deep" in reason
    just_inside = {"k": ["x"] * 255 + ["https://ok.example.com/p"]}
    assert plugin.evaluate_egress(_tool(just_inside), config=CONFIG)[0] == GovDecision.ALLOW


def test_hosts_are_read_from_urls_and_network_path_references() -> None:
    assert hosts_in({"a": "https://Ok.Example.com:8443/p?q=1"}) == ["ok.example.com"]
    assert hosts_in({"a": "//Evil.test/x"}) == ["evil.test"]
    assert hosts_in({"a": "evil.test/x", "b": "file:///etc/passwd"}) == []
    assert host_allowed("a.b.example.com", ("*.example.com",)) and not host_allowed("example.com", ("*.example.com",))
    plugin = _plugin(allowed_hosts=["ok.example.com"])
    assert plugin.evaluate_egress(_tool({"u": "//evil.test/x"}), config=CONFIG)[0] == GovDecision.BLOCK


def test_no_allow_list_is_refused_at_start() -> None:
    # kills: a missing list read as "no restriction"
    with pytest.raises(ValueError):
        EgressAllowlistPlugin()
