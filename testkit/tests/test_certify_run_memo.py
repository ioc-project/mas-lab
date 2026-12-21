#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run of ``certify-all`` reads and hashes the kernel and the kit once per kind; the hashes are the same."""

from __future__ import annotations

import pytest
from mas.testkit import certify

KINDS = ("admission", "design_pattern", "step")


@pytest.mark.parametrize("kind_name", KINDS)
def test_the_memo_of_a_run_changes_no_hash(kind_name):
    # kills: a cache that returns another kind's hashes, or one that outlives the run and hides an edit
    k = certify.kind(kind_name)
    assert k is not None
    cls, _ = k.load(certify.registered(kind_name)[0])
    alone = certify.fingerprint(k, cls, {})
    with certify._run_scope():
        first = certify.fingerprint(k, cls, {})
        second = certify.fingerprint(k, cls, {})
        files = certify.inputs(k, cls)
    assert alone == first == second
    assert files == certify.inputs(k, cls)


def test_nothing_is_kept_outside_a_run():
    with certify._run_scope():
        certify.fingerprint(*_one("admission"), {})
    assert certify._RUN_MEMO is None


def test_two_kinds_in_one_run_keep_their_own_hashes():
    with certify._run_scope():
        a = certify.fingerprint(*_one("admission"), {})
        b = certify.fingerprint(*_one("step"), {})
    assert a["checks"] != b["checks"] or a["kernel"] != b["kernel"]


def _one(kind_name):
    k = certify.kind(kind_name)
    assert k is not None
    cls, _ = k.load(certify.registered(kind_name)[0])
    return k, cls
