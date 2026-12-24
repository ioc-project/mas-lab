#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from mas.runtime.catalog.config import library_from_row


def test_library_from_row_keeps_the_connection_pipeline() -> None:
    config = library_from_row(
        {
            "id": "docs",
            "protocol": "github",
            "url": "https://github.com/acme/skills",
            "pipeline": [{"layer": "identity", "for": ["catalog"]}],
        }
    )
    assert config.connection["pipeline"][0]["layer"] == "identity"
