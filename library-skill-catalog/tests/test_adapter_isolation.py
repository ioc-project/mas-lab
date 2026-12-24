#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "mas" / "library" / "skill_catalog"


def test_site_adapter_does_not_import_protocol_plugins() -> None:
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "library_ioa" not in text, path
