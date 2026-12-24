#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from mas.library.skill_catalog import known_sources, package_root


def test_known_sources_are_protocol_names_only() -> None:
    rows = known_sources()
    assert {row["protocol"] for row in rows} <= {"github", "http-index", "mcp", "skills-library"}
    assert any(row["id"] == "skills-library" for row in rows)
    assert (package_root() / "library.yaml").is_file()
