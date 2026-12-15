#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The one http timeout rule: a number the spec sets, else the transport budget."""

from __future__ import annotations

from mas.runtime.transport.http_timeout import CONNECT_TIMEOUT_S, READ_TIMEOUT_S, http_timeout


def test_unset_is_the_transport_budget_not_unbounded() -> None:
    # kills: None passed to httpx (no timeout at all), or a different budget per client
    timeout = http_timeout(None)
    assert (timeout.connect, timeout.read) == (CONNECT_TIMEOUT_S, READ_TIMEOUT_S) == (30.0, 300.0)


def test_a_set_value_replaces_the_whole_budget() -> None:
    # kills: the set value applying to one phase only
    timeout = http_timeout(7)
    assert {timeout.connect, timeout.read, timeout.write, timeout.pool} == {7.0}
