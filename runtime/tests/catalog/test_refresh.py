#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from mas.runtime.catalog.refresh import should_refresh
from mas.runtime.catalog.types import RefreshPolicy


def test_locked_run_never_refreshes() -> None:
    policy = RefreshPolicy(mode="always", ttl_seconds=1)
    assert should_refresh(policy, now=100.0, cached_at=0.0, locked=True) is False


def test_never_mode() -> None:
    policy = RefreshPolicy(mode="never", ttl_seconds=1)
    assert should_refresh(policy, now=100.0, cached_at=0.0, locked=False) is False


def test_ttl_with_fake_clock() -> None:
    policy = RefreshPolicy(mode="ttl", ttl_seconds=60)
    assert should_refresh(policy, now=10.0, cached_at=10.0, locked=False) is False
    assert should_refresh(policy, now=70.0, cached_at=10.0, locked=False) is True
    assert should_refresh(policy, now=10.0, cached_at=None, locked=False) is True


def test_always_and_on_change() -> None:
    assert should_refresh(RefreshPolicy(mode="always"), now=1.0, cached_at=1.0, locked=False) is True
    assert should_refresh(RefreshPolicy(mode="on-change"), now=1.0, cached_at=1.0, locked=False) is True
