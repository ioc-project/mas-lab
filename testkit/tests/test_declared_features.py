#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A shipped plugin that has an optional feature must declare it, or the kit never asks it about it."""

from __future__ import annotations

from mas.testkit import declared


def test_no_shipped_plugin_has_a_feature_it_does_not_declare() -> None:
    assert declared.problems() == []


def test_the_cases_decided_are_the_documented_ones() -> None:
    assert set(declared.CHECKS) == {"identity_scheme", "retrier", "executor"}
    assert declared.problems_of("scheduler", object) == []  # a kind it does not decide


def test_an_identity_scheme_that_subclasses_an_interface_without_the_capability_is_found() -> None:
    from mas.testkit.reference.identity import Wallet

    class Quiet(Wallet):
        capabilities = frozenset({"verify", "handshake", "describe", "revoke"})  # no delegate

    class Claims(Wallet):
        capabilities = frozenset({*Wallet.capabilities, "issue"})  # no Issuer

    assert declared.problems_of("identity_scheme", Wallet) == []
    assert declared.problems_of("identity_scheme", Quiet) == [
        "subclasses Delegator and does not list 'delegate' in capabilities"
    ]
    assert declared.problems_of("identity_scheme", Claims) == [
        "lists 'issue' in capabilities and does not subclass Issuer"
    ]


def test_a_retrier_that_keeps_a_setting_it_does_not_list_is_found() -> None:
    from mas.testkit.reference.retrier import Retrier

    class Hidden(Retrier):
        PARAMS = frozenset({"backoff_s"})

    class Needs:
        def __init__(self, x):  # the kit gives it settings: nothing to read
            pass

    assert declared.problems_of("retrier", Retrier) == []
    assert declared.problems_of("retrier", Hidden) == ["keeps max_attempts and does not list it in PARAMS"]
    assert declared.problems_of("retrier", Needs) == []


def test_an_executor_that_keeps_a_timeout_the_kit_cannot_see_is_found() -> None:
    from mas.testkit.reference.executor import Executor

    class Hidden:
        def __init__(self):
            self.timeout = 5

    class Needs:
        def __init__(self, x):
            pass

    assert declared.problems_of("executor", Executor) == []
    assert declared.problems_of("executor", Hidden) == [
        "keeps timeout on its instances and has no timeout_s on its class"
    ]
    assert declared.problems_of("executor", Needs) == []
