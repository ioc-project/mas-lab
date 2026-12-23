#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from mas.runtime.catalog.text import DESCRIPTION_MAX, cap_description


def test_cap_description_strips_nuls_and_length() -> None:
    assert cap_description("  hello\x00world  ") == "helloworld"
    assert len(cap_description("x" * (DESCRIPTION_MAX + 50))) == DESCRIPTION_MAX
