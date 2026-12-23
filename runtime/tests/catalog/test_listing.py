#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest
from mas.runtime.catalog.errors import NotFound
from mas.runtime.catalog.listing import page_start


def test_page_start_refuses_a_cursor_that_is_not_an_offset() -> None:
    assert page_start(None) == 0
    assert page_start("3") == 3
    with pytest.raises(NotFound, match="cursor"):
        page_start("not-a-page")
