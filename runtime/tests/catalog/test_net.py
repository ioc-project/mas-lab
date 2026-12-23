#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import pytest
from mas.runtime.catalog.config import enforce_allow_lists
from mas.runtime.catalog.errors import NotFound
from mas.runtime.catalog.types import LibraryConfig, Resolved, TrustPolicy


def test_allow_lists_refuse_unknown_host_and_publisher() -> None:
    resolved = Resolved(name="pdf", kind="skill", version="1", digest="sha256:" + "ab" * 32, publisher="acme")
    host_cfg = LibraryConfig(
        id="team",
        protocol="github",
        url="https://github.com/acme/skills",
        trust=TrustPolicy(allow_sources=("other.example",)),
    )
    with pytest.raises(NotFound, match="allow_sources"):
        enforce_allow_lists(host_cfg, resolved)
    pub_cfg = LibraryConfig(
        id="team",
        protocol="github",
        url="https://github.com/acme/skills",
        trust=TrustPolicy(allow_publishers=("other",)),
    )
    with pytest.raises(NotFound, match="allow_publishers"):
        enforce_allow_lists(pub_cfg, resolved)
    ok = LibraryConfig(
        id="team",
        protocol="github",
        url="https://github.com/acme/skills",
        trust=TrustPolicy(allow_sources=("github.com",), allow_publishers=("acme",)),
    )
    enforce_allow_lists(ok, resolved)
