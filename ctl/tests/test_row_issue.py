#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""ctl asks the plugin behind an Application row what is wrong with it, by the row's protocol."""

from __future__ import annotations

import pytest
from mas.ctl.infra.row_issue import endpoint_rows, row_issue


def test_the_plugin_that_declares_a_row_check_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    import library_ioa.plugins.a2a.grpc_extra as extra

    monkeypatch.setattr(extra, "grpc_is_importable", lambda: False)
    issue = row_issue({"protocol": "a2a+grpc", "url": "http://x"})
    assert issue is not None and "a2a-grpc" in issue and "protocol: a2a+grpc" in issue
    monkeypatch.setattr(extra, "grpc_is_importable", lambda: True)
    assert row_issue({"protocol": "a2a+grpc", "url": "http://x"}) is None


@pytest.mark.parametrize("row", [None, "a2a", {}, {"protocol": "a2a", "url": "http://x"}, {"protocol": "no-such"}])
def test_a_row_nobody_checks_has_no_issue(row: object) -> None:
    assert row_issue(row) is None


def test_endpoint_rows_are_found_anywhere_in_a_document() -> None:
    doc = {"spec": {"endpoints": {"a": {"protocol": "a2a"}, "b": 3}}, "list": [{"endpoints": {"c": {"url": "u"}}}]}
    assert endpoint_rows(doc) == [("spec.endpoints.a", {"protocol": "a2a"}), ("list[0].endpoints.c", {"url": "u"})]
